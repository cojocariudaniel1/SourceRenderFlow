#define WIN32_LEAN_AND_MEAN
#define NOMINMAX

#include <windows.h>
#include <shellapi.h>
#include <d3d11.h>
#include <d3dcompiler.h>
#include <dxgi1_2.h>
#include <dxgi1_4.h>

#include <MinHook.h>

#include <atomic>
#include <cstdio>
#include <cstdint>
#include <cstring>
#include <cwchar>
#include <cwctype>
#include <iomanip>
#include <limits>
#include <sstream>
#include <string>
#include <vector>

#pragma comment(lib, "d3d11.lib")
#pragma comment(lib, "d3dcompiler.lib")
#pragma comment(lib, "dxgi.lib")
#pragma comment(lib, "shell32.lib")
#pragma comment(lib, "user32.lib")

namespace
{

    constexpr wchar_t kProbeVersion[] = L"0.3.0";
    constexpr std::size_t kCandidateSlots = 8;
    constexpr UINT kMinimumCandidateWidth = 320;
    constexpr UINT kMinimumCandidateHeight = 200;
    constexpr std::uint64_t kCandidateReinspectMilliseconds = 1000;

    using PresentFn = HRESULT(STDMETHODCALLTYPE *)(IDXGISwapChain *, UINT, UINT);
    using Present1Fn = HRESULT(STDMETHODCALLTYPE *)(
        IDXGISwapChain1 *, UINT, UINT, const DXGI_PRESENT_PARAMETERS *);
    using ResizeBuffersFn = HRESULT(STDMETHODCALLTYPE *)(
        IDXGISwapChain *, UINT, UINT, UINT, DXGI_FORMAT, UINT);
    using CreateInterfaceFn = void *(*)(const char *, int *);
    using FrameStageNotifyFn = void(__fastcall *)(void *client, int stage);

    constexpr std::size_t kFrameStageNotifyVtableIndex = 36;
    constexpr int kFrameRenderEnd = 6;

    HMODULE g_module = nullptr;
    HANDLE g_singleton_mutex = nullptr;
    HANDLE g_diagnostic_mapping = nullptr;

    struct ProbeDiagnostics
    {
        DWORD magic = 0x53524650; // "SRFP"
        DWORD version = 1;
        volatile LONG stage = 0;
        volatile LONG last_error = 0;
        wchar_t control_directory[1024]{};
        wchar_t log_path[1024]{};
    };

    ProbeDiagnostics *g_diagnostics = nullptr;

    PresentFn g_original_present = nullptr;
    Present1Fn g_original_present1 = nullptr;
    ResizeBuffersFn g_original_resize_buffers = nullptr;
    FrameStageNotifyFn g_original_frame_stage_notify = nullptr;

    void *g_present_target = nullptr;
    void *g_present1_target = nullptr;
    void *g_resize_buffers_target = nullptr;
    void *g_frame_stage_notify_target = nullptr;

    std::atomic<bool> g_hooks_installed{false};
    std::atomic<bool> g_accept_callbacks{false};
    std::atomic<bool> g_snapshot_requested{false};
    std::atomic<LONG> g_snapshot_result{0};
    std::atomic<LONG> g_pair_remaining{0};
    std::atomic<LONG> g_pair_result{0};
    std::atomic<std::uint64_t> g_snapshot_sequence{0};

    std::atomic<IDXGISwapChain *> g_selected_swap_chain{nullptr};
    std::atomic<std::uint64_t> g_selected_area{0};
    std::atomic<std::uintptr_t> g_selected_window{0};
    std::atomic<std::uint64_t> g_selection_generation{0};

    std::atomic<std::uint64_t> g_total_presents{0};
    std::atomic<std::uint64_t> g_present_calls{0};
    std::atomic<std::uint64_t> g_present1_calls{0};
    std::atomic<bool> g_capture_armed{false};
    std::atomic<bool> g_capture_failed{false};
    std::atomic<bool> g_capture_ever_failed{false};
    std::atomic<bool> g_capture_finalize_requested{false};
    std::atomic<std::uint64_t> g_capture_source_samples{0};
    std::atomic<std::uint64_t> g_capture_output_frames{0};
    std::atomic<std::uint64_t> g_capture_start_total{0};
    std::atomic<std::uint64_t> g_capture_start_present{0};
    std::atomic<std::uint64_t> g_capture_start_present1{0};
    std::atomic<std::uint64_t> g_first_present_qpc{0};
    std::atomic<std::uint64_t> g_last_present_qpc{0};
    std::atomic<bool> g_frame_stage_hook_installed{false};
    std::atomic<bool> g_capture_engine_sync{false};
    std::atomic<std::uint64_t> g_engine_render_ends{0};
    std::atomic<std::uint64_t> g_capture_start_engine_render_ends{0};
    std::atomic<std::uint64_t> g_last_sampled_engine_render_end{0};
    std::atomic<std::uint64_t> g_missed_engine_render_ends{0};
    std::atomic<std::uint64_t> g_frame_stage_calls[8]{};
    std::atomic<std::uint64_t> g_resize_count{0};
    std::atomic<UINT> g_last_sync_interval{0};
    std::atomic<UINT> g_last_present_flags{0};
    std::atomic<LONG> g_last_present_result{S_OK};

    std::atomic<UINT> g_width{0};
    std::atomic<UINT> g_height{0};
    std::atomic<UINT> g_format{DXGI_FORMAT_UNKNOWN};
    std::atomic<UINT> g_sample_count{0};
    std::atomic<UINT> g_buffer_count{0};
    std::atomic<UINT> g_swap_effect{0};
    std::atomic<UINT> g_feature_level{0};
    std::atomic<UINT> g_device_flags{0};
    std::atomic<LONG> g_adapter_luid_high{0};
    std::atomic<DWORD> g_adapter_luid_low{0};

    wchar_t g_control_directory[32768]{};
    wchar_t g_log_path[32768]{};
    wchar_t g_snapshot_path[32768]{};
    wchar_t g_pair_paths[2][32768]{};

    thread_local bool g_inside_present = false;
    SRWLOCK g_candidate_lock = SRWLOCK_INIT;
    SRWLOCK g_selection_lock = SRWLOCK_INIT;
    SRWLOCK g_recorder_lock = SRWLOCK_INIT;

#pragma pack(push, 1)
    struct CaptureConfig
    {
        char magic[4];
        std::uint32_t version;
        std::uint32_t source_fps;
        std::uint32_t output_fps;
        float exposure;
        std::uint32_t encoder;
    };
#pragma pack(pop)

    constexpr std::uint32_t kEncoderDnxhr = 1;
    constexpr std::uint32_t kEncoderYoutube = 2;
    CaptureConfig g_capture_config{
        {'S', 'R', 'F', 'C'}, 3, 3600, 60, 0.5f, kEncoderDnxhr};
    ID3D11Device *g_record_device = nullptr;
    ID3D11DeviceContext *g_record_context = nullptr;
    ID3D11Texture2D *g_accum_texture = nullptr;
    ID3D11UnorderedAccessView *g_accum_uav = nullptr;
    ID3D11ShaderResourceView *g_accum_srv = nullptr;
    ID3D11Texture2D *g_sample_texture = nullptr;
    ID3D11ShaderResourceView *g_sample_srv = nullptr;
    bool g_source_srv_decodes_srgb = false;
    constexpr UINT kOutputPlanes = 3;
    constexpr UINT kReadbackSlots = 4;
    ID3D11Texture2D *g_output_textures[kOutputPlanes]{};
    ID3D11UnorderedAccessView *g_output_uavs[kOutputPlanes]{};
    ID3D11Texture2D *
        g_output_staging[kReadbackSlots][kOutputPlanes]{};
    ID3D11ComputeShader *g_accum_shader = nullptr;
    ID3D11ComputeShader *g_finish_shader = nullptr;
    ID3D11Buffer *g_weight_buffer = nullptr;
    ID3D11Buffer *g_finish_buffer = nullptr;
    UINT g_record_width = 0;
    UINT g_record_height = 0;
    DXGI_FORMAT g_record_source_format = DXGI_FORMAT_UNKNOWN;
    UINT g_samples_per_frame = 0;
    UINT g_exposure_samples = 0;
    UINT g_sample_in_frame = 0;
    UINT g_output_plane_count = 0;
    UINT g_readback_write_index = 0;
    UINT g_readback_read_index = 0;
    UINT g_readback_pending = 0;
    std::vector<std::uint8_t> g_frame_readback_buffer;
    std::size_t g_frame_readback_bytes = 0;
    HANDLE g_ffmpeg_stdin = INVALID_HANDLE_VALUE;
    HANDLE g_ffmpeg_process = nullptr;
    wchar_t g_video_path[32768]{};
    wchar_t g_ffmpeg_path[32768]{};
    wchar_t g_output_directory[32768]{};

    struct CandidateSlot
    {
        IDXGISwapChain *pointer = nullptr;
        std::uint64_t last_seen_qpc = 0;
        std::uint64_t last_inspected_qpc = 0;
    };

    CandidateSlot g_candidates[kCandidateSlots];

    class PresentRecursionScope
    {
    public:
        PresentRecursionScope() noexcept
            : outermost_(!g_inside_present)
        {
            if (outermost_)
            {
                g_inside_present = true;
            }
        }

        ~PresentRecursionScope() noexcept
        {
            if (outermost_)
            {
                g_inside_present = false;
            }
        }

        bool outermost() const noexcept
        {
            return outermost_;
        }

    private:
        bool outermost_;
    };

    struct SwapChainInfo
    {
        UINT width = 0;
        UINT height = 0;
        DXGI_FORMAT format = DXGI_FORMAT_UNKNOWN;
        UINT sample_count = 0;
        UINT buffer_count = 0;
        DXGI_SWAP_EFFECT swap_effect = DXGI_SWAP_EFFECT_DISCARD;
        HWND output_window = nullptr;
        D3D_FEATURE_LEVEL feature_level = D3D_FEATURE_LEVEL_9_1;
        UINT device_flags = 0;
        LUID adapter_luid{};
    };

    std::string WideToUtf8(const wchar_t *value)
    {
        if (value == nullptr || value[0] == L'\0')
        {
            return {};
        }

        const int required = WideCharToMultiByte(
            CP_UTF8, 0, value, -1, nullptr, 0, nullptr, nullptr);
        if (required <= 1)
        {
            return {};
        }

        std::string result(static_cast<std::size_t>(required), '\0');
        WideCharToMultiByte(
            CP_UTF8,
            0,
            value,
            -1,
            result.data(),
            required,
            nullptr,
            nullptr);
        result.resize(static_cast<std::size_t>(required - 1));
        return result;
    }

    std::string JsonEscape(const std::string &value)
    {
        std::ostringstream escaped;
        for (const unsigned char character : value)
        {
            switch (character)
            {
            case '"':
                escaped << "\\\"";
                break;
            case '\\':
                escaped << "\\\\";
                break;
            case '\b':
                escaped << "\\b";
                break;
            case '\f':
                escaped << "\\f";
                break;
            case '\n':
                escaped << "\\n";
                break;
            case '\r':
                escaped << "\\r";
                break;
            case '\t':
                escaped << "\\t";
                break;
            default:
                if (character < 0x20)
                {
                    escaped << "\\u"
                            << std::hex << std::setw(4) << std::setfill('0')
                            << static_cast<unsigned int>(character)
                            << std::dec;
                }
                else
                {
                    escaped << static_cast<char>(character);
                }
            }
        }
        return escaped.str();
    }

    std::string UtcTimestamp()
    {
        SYSTEMTIME time{};
        GetSystemTime(&time);

        char buffer[40]{};
        sprintf_s(
            buffer,
            "%04u-%02u-%02uT%02u:%02u:%02u.%03uZ",
            time.wYear,
            time.wMonth,
            time.wDay,
            time.wHour,
            time.wMinute,
            time.wSecond,
            time.wMilliseconds);
        return buffer;
    }

    void AppendEvent(const std::string &fields)
    {
        if (g_log_path[0] == L'\0')
        {
            return;
        }

        const std::string line =
            "{\"timestamp_utc\":\"" + UtcTimestamp() + "\"," + fields + "}\r\n";

        HANDLE file = CreateFileW(
            g_log_path,
            FILE_APPEND_DATA,
            FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
            nullptr,
            OPEN_ALWAYS,
            FILE_ATTRIBUTE_NORMAL,
            nullptr);
        if (file == INVALID_HANDLE_VALUE)
        {
            if (g_diagnostics != nullptr)
            {
                InterlockedExchange(
                    &g_diagnostics->last_error,
                    static_cast<LONG>(GetLastError()));
            }
            return;
        }

        DWORD written = 0;
        WriteFile(
            file,
            line.data(),
            static_cast<DWORD>(line.size()),
            &written,
            nullptr);
        CloseHandle(file);
    }

    void SetDiagnosticStage(LONG stage)
    {
        if (g_diagnostics != nullptr)
        {
            InterlockedExchange(&g_diagnostics->stage, stage);
        }
    }

    bool InitializeDiagnostics()
    {
        wchar_t mapping_name[128]{};
        swprintf_s(
            mapping_name,
            L"Local\\SourceRenderFlowCaptureProbeState_%lu",
            GetCurrentProcessId());

        g_diagnostic_mapping = CreateFileMappingW(
            INVALID_HANDLE_VALUE,
            nullptr,
            PAGE_READWRITE,
            0,
            sizeof(ProbeDiagnostics),
            mapping_name);
        if (g_diagnostic_mapping == nullptr)
        {
            return false;
        }

        g_diagnostics = static_cast<ProbeDiagnostics *>(MapViewOfFile(
            g_diagnostic_mapping,
            FILE_MAP_READ | FILE_MAP_WRITE,
            0,
            0,
            sizeof(ProbeDiagnostics)));
        if (g_diagnostics == nullptr)
        {
            CloseHandle(g_diagnostic_mapping);
            g_diagnostic_mapping = nullptr;
            return false;
        }

        ZeroMemory(g_diagnostics, sizeof(ProbeDiagnostics));
        g_diagnostics->magic = 0x53524650;
        g_diagnostics->version = 1;
        wcscpy_s(
            g_diagnostics->control_directory,
            ARRAYSIZE(g_diagnostics->control_directory),
            g_control_directory);
        wcscpy_s(
            g_diagnostics->log_path,
            ARRAYSIZE(g_diagnostics->log_path),
            g_log_path);
        return true;
    }

    void FreeDiagnostics()
    {
        if (g_diagnostics != nullptr)
        {
            UnmapViewOfFile(g_diagnostics);
            g_diagnostics = nullptr;
        }
        if (g_diagnostic_mapping != nullptr)
        {
            CloseHandle(g_diagnostic_mapping);
            g_diagnostic_mapping = nullptr;
        }
    }

    bool EndsWithInsensitive(const std::wstring &value, const std::wstring &suffix)
    {
        if (suffix.empty() || value.size() < suffix.size())
        {
            return false;
        }

        const std::size_t offset = value.size() - suffix.size();
        for (std::size_t index = 0; index < suffix.size(); ++index)
        {
            if (std::towlower(value[offset + index]) !=
                std::towlower(suffix[index]))
            {
                return false;
            }
        }
        return true;
    }

    bool IsExpectedOfflineTarget()
    {
        wchar_t executable[32768]{};
        const DWORD executable_length =
            GetModuleFileNameW(nullptr, executable, ARRAYSIZE(executable));
        if (executable_length == 0 || executable_length == ARRAYSIZE(executable))
        {
            return false;
        }

        const std::wstring executable_path(executable, executable_length);
        if (!EndsWithInsensitive(
                executable_path,
                L"\\Momentum Mod Playtest\\bin\\win64\\momentum.exe"))
        {
            return false;
        }

        int argument_count = 0;
        wchar_t **arguments = CommandLineToArgvW(
            GetCommandLineW(), &argument_count);
        if (arguments == nullptr)
        {
            return false;
        }

        bool insecure = false;
        for (int index = 0; index < argument_count; ++index)
        {
            if (_wcsicmp(arguments[index], L"-insecure") == 0)
            {
                insecure = true;
                break;
            }
        }
        LocalFree(arguments);
        return insecure;
    }

    bool InitializeControlPaths()
    {
        wchar_t local_app_data[32768]{};
        DWORD length = GetEnvironmentVariableW(
            L"LOCALAPPDATA", local_app_data, ARRAYSIZE(local_app_data));

        if (length == 0 || length >= ARRAYSIZE(local_app_data))
        {
            length = GetTempPathW(ARRAYSIZE(local_app_data), local_app_data);
            if (length == 0 || length >= ARRAYSIZE(local_app_data))
            {
                return false;
            }
        }

        const std::wstring application_directory =
            std::wstring(local_app_data, length) + L"\\SourceRenderFlow";
        if (application_directory.size() >= ARRAYSIZE(g_control_directory))
        {
            return false;
        }
        CreateDirectoryW(application_directory.c_str(), nullptr);

        const std::wstring control_directory =
            application_directory + L"\\capture_probe";
        if (control_directory.size() >= ARRAYSIZE(g_control_directory))
        {
            return false;
        }
        CreateDirectoryW(control_directory.c_str(), nullptr);
        wcscpy_s(g_control_directory, control_directory.c_str());

        const DWORD process_id = GetCurrentProcessId();
        const std::wstring log_path =
            control_directory + L"\\capture_probe_" +
            std::to_wstring(process_id) + L".jsonl";
        if (log_path.size() >= ARRAYSIZE(g_log_path))
        {
            return false;
        }
        wcscpy_s(g_log_path, log_path.c_str());

        return true;
    }

    std::wstring ControlFilePath(const wchar_t *prefix)
    {
        return std::wstring(g_control_directory) + L"\\" + prefix + L"_" +
               std::to_wstring(GetCurrentProcessId()) + L".request";
    }

    bool ConsumeControlFile(const std::wstring &path)
    {
        const DWORD attributes = GetFileAttributesW(path.c_str());
        if (attributes == INVALID_FILE_ATTRIBUTES ||
            (attributes & FILE_ATTRIBUTE_DIRECTORY) != 0)
        {
            return false;
        }

        return DeleteFileW(path.c_str()) != FALSE;
    }

    const char *FormatName(DXGI_FORMAT format)
    {
        switch (format)
        {
        case DXGI_FORMAT_R8G8B8A8_UNORM:
            return "R8G8B8A8_UNORM";
        case DXGI_FORMAT_R8G8B8A8_UNORM_SRGB:
            return "R8G8B8A8_UNORM_SRGB";
        case DXGI_FORMAT_B8G8R8A8_UNORM:
            return "B8G8R8A8_UNORM";
        case DXGI_FORMAT_B8G8R8A8_UNORM_SRGB:
            return "B8G8R8A8_UNORM_SRGB";
        case DXGI_FORMAT_B8G8R8X8_UNORM:
            return "B8G8R8X8_UNORM";
        case DXGI_FORMAT_B8G8R8X8_UNORM_SRGB:
            return "B8G8R8X8_UNORM_SRGB";
        case DXGI_FORMAT_R10G10B10A2_UNORM:
            return "R10G10B10A2_UNORM";
        case DXGI_FORMAT_R16G16B16A16_FLOAT:
            return "R16G16B16A16_FLOAT";
        default:
            return "UNKNOWN_OR_OTHER";
        }
    }

    const char *FeatureLevelName(D3D_FEATURE_LEVEL level)
    {
        switch (level)
        {
        case D3D_FEATURE_LEVEL_12_1:
            return "12_1";
        case D3D_FEATURE_LEVEL_12_0:
            return "12_0";
        case D3D_FEATURE_LEVEL_11_1:
            return "11_1";
        case D3D_FEATURE_LEVEL_11_0:
            return "11_0";
        case D3D_FEATURE_LEVEL_10_1:
            return "10_1";
        case D3D_FEATURE_LEVEL_10_0:
            return "10_0";
        default:
            return "other";
        }
    }

    bool InspectSwapChain(IDXGISwapChain *swap_chain, SwapChainInfo *info)
    {
        if (swap_chain == nullptr || info == nullptr)
        {
            return false;
        }

        DXGI_SWAP_CHAIN_DESC swap_description{};
        if (FAILED(swap_chain->GetDesc(&swap_description)))
        {
            return false;
        }

        DWORD window_process_id = 0;
        if (swap_description.OutputWindow != nullptr)
        {
            GetWindowThreadProcessId(
                swap_description.OutputWindow, &window_process_id);
            if (window_process_id != GetCurrentProcessId())
            {
                return false;
            }
        }

        ID3D11Texture2D *back_buffer = nullptr;
        D3D11_TEXTURE2D_DESC texture_description{};
        if (FAILED(swap_chain->GetBuffer(
                0,
                __uuidof(ID3D11Texture2D),
                reinterpret_cast<void **>(&back_buffer))))
        {
            return false;
        }
        back_buffer->GetDesc(&texture_description);
        back_buffer->Release();

        info->width = texture_description.Width != 0
                          ? texture_description.Width
                          : swap_description.BufferDesc.Width;
        info->height = texture_description.Height != 0
                           ? texture_description.Height
                           : swap_description.BufferDesc.Height;
        info->format = texture_description.Format != DXGI_FORMAT_UNKNOWN
                           ? texture_description.Format
                           : swap_description.BufferDesc.Format;
        info->sample_count = texture_description.SampleDesc.Count != 0
                                 ? texture_description.SampleDesc.Count
                                 : swap_description.SampleDesc.Count;
        info->buffer_count = swap_description.BufferCount;
        info->swap_effect = swap_description.SwapEffect;
        info->output_window = swap_description.OutputWindow;

        ID3D11Device *device = nullptr;
        if (FAILED(swap_chain->GetDevice(
                __uuidof(ID3D11Device), reinterpret_cast<void **>(&device))))
        {
            return false;
        }

        info->feature_level = device->GetFeatureLevel();
        info->device_flags = device->GetCreationFlags();

        IDXGIDevice *dxgi_device = nullptr;
        if (SUCCEEDED(device->QueryInterface(
                __uuidof(IDXGIDevice),
                reinterpret_cast<void **>(&dxgi_device))))
        {
            IDXGIAdapter *adapter = nullptr;
            if (SUCCEEDED(dxgi_device->GetAdapter(&adapter)))
            {
                DXGI_ADAPTER_DESC adapter_description{};
                if (SUCCEEDED(adapter->GetDesc(&adapter_description)))
                {
                    info->adapter_luid = adapter_description.AdapterLuid;
                }
                adapter->Release();
            }
            dxgi_device->Release();
        }
        device->Release();

        return info->width >= kMinimumCandidateWidth &&
               info->height >= kMinimumCandidateHeight;
    }

    void ApplySelectedSwapChain(
        IDXGISwapChain *swap_chain,
        const SwapChainInfo &info)
    {
        const IDXGISwapChain *previous =
            g_selected_swap_chain.load(std::memory_order_acquire);
        if (previous != swap_chain)
        {
            g_total_presents.store(0, std::memory_order_relaxed);
            g_first_present_qpc.store(0, std::memory_order_relaxed);
            g_last_present_qpc.store(0, std::memory_order_relaxed);
            g_resize_count.store(0, std::memory_order_relaxed);
        }

        g_width.store(info.width, std::memory_order_relaxed);
        g_height.store(info.height, std::memory_order_relaxed);
        g_format.store(static_cast<UINT>(info.format), std::memory_order_relaxed);
        g_sample_count.store(info.sample_count, std::memory_order_relaxed);
        g_buffer_count.store(info.buffer_count, std::memory_order_relaxed);
        g_swap_effect.store(
            static_cast<UINT>(info.swap_effect), std::memory_order_relaxed);
        g_feature_level.store(
            static_cast<UINT>(info.feature_level), std::memory_order_relaxed);
        g_device_flags.store(info.device_flags, std::memory_order_relaxed);
        g_adapter_luid_high.store(
            info.adapter_luid.HighPart, std::memory_order_relaxed);
        g_adapter_luid_low.store(
            info.adapter_luid.LowPart, std::memory_order_relaxed);
        g_selected_window.store(
            reinterpret_cast<std::uintptr_t>(info.output_window),
            std::memory_order_relaxed);
        g_selected_area.store(
            static_cast<std::uint64_t>(info.width) * info.height,
            std::memory_order_relaxed);
        g_selected_swap_chain.store(swap_chain, std::memory_order_release);
        g_selection_generation.fetch_add(1, std::memory_order_release);
    }

    void ConsiderSwapChainCandidate(
        IDXGISwapChain *swap_chain,
        bool force_inspection = false)
    {
        if (swap_chain == nullptr)
        {
            return;
        }
        if (!force_inspection &&
            g_selected_swap_chain.load(std::memory_order_acquire) == swap_chain)
        {
            return;
        }

        LARGE_INTEGER now_value{};
        LARGE_INTEGER frequency_value{};
        QueryPerformanceCounter(&now_value);
        QueryPerformanceFrequency(&frequency_value);
        const std::uint64_t now =
            static_cast<std::uint64_t>(now_value.QuadPart);
        const std::uint64_t reinspect_ticks =
            static_cast<std::uint64_t>(frequency_value.QuadPart) *
            kCandidateReinspectMilliseconds / 1000;

        bool should_inspect = false;
        AcquireSRWLockExclusive(&g_candidate_lock);

        CandidateSlot *matching = nullptr;
        CandidateSlot *replacement = nullptr;
        for (CandidateSlot &slot : g_candidates)
        {
            if (slot.pointer == swap_chain)
            {
                matching = &slot;
                break;
            }
            if (replacement == nullptr ||
                slot.pointer == nullptr ||
                slot.last_seen_qpc < replacement->last_seen_qpc)
            {
                replacement = &slot;
                if (slot.pointer == nullptr)
                {
                    continue;
                }
            }
        }

        CandidateSlot *slot = matching != nullptr ? matching : replacement;
        if (slot != nullptr)
        {
            if (matching == nullptr)
            {
                slot->pointer = swap_chain;
                slot->last_inspected_qpc = 0;
            }
            slot->last_seen_qpc = now;

            if (force_inspection ||
                slot->last_inspected_qpc == 0 ||
                now >= slot->last_inspected_qpc + reinspect_ticks)
            {
                slot->last_inspected_qpc = now;
                should_inspect = true;
            }
        }
        ReleaseSRWLockExclusive(&g_candidate_lock);

        if (!should_inspect)
        {
            return;
        }

        SwapChainInfo info{};
        if (!InspectSwapChain(swap_chain, &info))
        {
            return;
        }

        const std::uint64_t candidate_area =
            static_cast<std::uint64_t>(info.width) * info.height;
        AcquireSRWLockExclusive(&g_selection_lock);

        const IDXGISwapChain *selected =
            g_selected_swap_chain.load(std::memory_order_acquire);
        const std::uint64_t selected_area =
            g_selected_area.load(std::memory_order_acquire);
        const std::uint64_t last_present =
            g_last_present_qpc.load(std::memory_order_acquire);
        const bool old_selection_is_stale =
            last_present != 0 &&
            now > last_present +
                      static_cast<std::uint64_t>(frequency_value.QuadPart / 2);

        if (selected == nullptr ||
            candidate_area > selected_area ||
            (old_selection_is_stale &&
             reinterpret_cast<std::uintptr_t>(info.output_window) ==
                 g_selected_window.load(std::memory_order_acquire)))
        {
            ApplySelectedSwapChain(swap_chain, info);
        }
        ReleaseSRWLockExclusive(&g_selection_lock);
    }

    bool IsSupportedSnapshotFormat(DXGI_FORMAT format)
    {
        return format == DXGI_FORMAT_R8G8B8A8_UNORM ||
               format == DXGI_FORMAT_R8G8B8A8_UNORM_SRGB ||
               format == DXGI_FORMAT_B8G8R8A8_UNORM ||
               format == DXGI_FORMAT_B8G8R8A8_UNORM_SRGB ||
               format == DXGI_FORMAT_B8G8R8X8_UNORM ||
               format == DXGI_FORMAT_B8G8R8X8_UNORM_SRGB;
    }

    bool IsSrgbFormat(DXGI_FORMAT format)
    {
        return format == DXGI_FORMAT_R8G8B8A8_UNORM_SRGB ||
               format == DXGI_FORMAT_B8G8R8A8_UNORM_SRGB ||
               format == DXGI_FORMAT_B8G8R8X8_UNORM_SRGB;
    }

    bool IsSupportedRecorderFormat(DXGI_FORMAT format)
    {
        // The current transfer-function assumptions are intentionally limited
        // to 8-bit SDR UNORM/sRGB swap-chain formats. HDR and scRGB require a
        // separate color-management path rather than silently applying gamma 2.2.
        return IsSupportedSnapshotFormat(format);
    }

    bool WriteSnapshotBmp(
        const D3D11_MAPPED_SUBRESOURCE &mapped,
        const D3D11_TEXTURE2D_DESC &description,
        const wchar_t *output_path)
    {
        const bool rgba =
            description.Format == DXGI_FORMAT_R8G8B8A8_UNORM ||
            description.Format == DXGI_FORMAT_R8G8B8A8_UNORM_SRGB;
        const bool bgrx =
            description.Format == DXGI_FORMAT_B8G8R8X8_UNORM ||
            description.Format == DXGI_FORMAT_B8G8R8X8_UNORM_SRGB;

        const std::uint64_t pixel_bytes =
            static_cast<std::uint64_t>(description.Width) *
            description.Height * 4;
        if (pixel_bytes > MAXDWORD)
        {
            return false;
        }

        BITMAPFILEHEADER file_header{};
        BITMAPINFOHEADER info_header{};

        file_header.bfType = 0x4D42;
        file_header.bfOffBits = sizeof(file_header) + sizeof(info_header);
        file_header.bfSize =
            file_header.bfOffBits + static_cast<DWORD>(pixel_bytes);

        info_header.biSize = sizeof(info_header);
        info_header.biWidth = static_cast<LONG>(description.Width);
        info_header.biHeight = -static_cast<LONG>(description.Height);
        info_header.biPlanes = 1;
        info_header.biBitCount = 32;
        info_header.biCompression = BI_RGB;
        info_header.biSizeImage = static_cast<DWORD>(pixel_bytes);

        HANDLE file = CreateFileW(
            output_path,
            GENERIC_WRITE,
            FILE_SHARE_READ,
            nullptr,
            CREATE_ALWAYS,
            FILE_ATTRIBUTE_NORMAL,
            nullptr);
        if (file == INVALID_HANDLE_VALUE)
        {
            return false;
        }

        DWORD written = 0;
        bool success =
            WriteFile(
                file,
                &file_header,
                sizeof(file_header),
                &written,
                nullptr) != FALSE &&
            written == sizeof(file_header) &&
            WriteFile(
                file,
                &info_header,
                sizeof(info_header),
                &written,
                nullptr) != FALSE &&
            written == sizeof(info_header);

        std::vector<std::uint8_t> converted_row(
            static_cast<std::size_t>(description.Width) * 4);

        for (UINT row_index = 0;
             success && row_index < description.Height;
             ++row_index)
        {
            const auto *source_row =
                static_cast<const std::uint8_t *>(mapped.pData) +
                static_cast<std::size_t>(row_index) * mapped.RowPitch;

            const std::uint8_t *output_row = source_row;
            if (rgba || bgrx)
            {
                for (UINT pixel = 0; pixel < description.Width; ++pixel)
                {
                    const std::size_t offset = static_cast<std::size_t>(pixel) * 4;
                    if (rgba)
                    {
                        converted_row[offset + 0] = source_row[offset + 2];
                        converted_row[offset + 1] = source_row[offset + 1];
                        converted_row[offset + 2] = source_row[offset + 0];
                    }
                    else
                    {
                        converted_row[offset + 0] = source_row[offset + 0];
                        converted_row[offset + 1] = source_row[offset + 1];
                        converted_row[offset + 2] = source_row[offset + 2];
                    }
                    converted_row[offset + 3] =
                        bgrx ? 255 : source_row[offset + 3];
                }
                output_row = converted_row.data();
            }

            const DWORD row_bytes = description.Width * 4;
            success =
                WriteFile(
                    file,
                    output_row,
                    row_bytes,
                    &written,
                    nullptr) != FALSE &&
                written == row_bytes;
        }

        CloseHandle(file);
        if (!success)
        {
            DeleteFileW(output_path);
        }
        return success;
    }

    bool CaptureSnapshot(IDXGISwapChain *swap_chain)
    {
        ID3D11Device *device = nullptr;
        if (FAILED(swap_chain->GetDevice(
                __uuidof(ID3D11Device), reinterpret_cast<void **>(&device))))
        {
            return false;
        }

        ID3D11DeviceContext *context = nullptr;
        device->GetImmediateContext(&context);

        UINT back_buffer_index = 0;
        IDXGISwapChain3 *swap_chain3 = nullptr;
        if (SUCCEEDED(swap_chain->QueryInterface(
                __uuidof(IDXGISwapChain3),
                reinterpret_cast<void **>(&swap_chain3))))
        {
            back_buffer_index = swap_chain3->GetCurrentBackBufferIndex();
            swap_chain3->Release();
        }

        ID3D11Texture2D *back_buffer = nullptr;
        HRESULT result = swap_chain->GetBuffer(
            back_buffer_index,
            __uuidof(ID3D11Texture2D),
            reinterpret_cast<void **>(&back_buffer));
        if (FAILED(result))
        {
            context->Release();
            device->Release();
            return false;
        }

        D3D11_TEXTURE2D_DESC source_description{};
        back_buffer->GetDesc(&source_description);
        if (!IsSupportedSnapshotFormat(source_description.Format))
        {
            back_buffer->Release();
            context->Release();
            device->Release();
            return false;
        }

        ID3D11Texture2D *resolved = nullptr;
        ID3D11Texture2D *copy_source = back_buffer;

        D3D11_TEXTURE2D_DESC single_sample_description = source_description;
        single_sample_description.SampleDesc.Count = 1;
        single_sample_description.SampleDesc.Quality = 0;
        single_sample_description.Usage = D3D11_USAGE_DEFAULT;
        single_sample_description.BindFlags = 0;
        single_sample_description.CPUAccessFlags = 0;
        single_sample_description.MiscFlags = 0;

        if (source_description.SampleDesc.Count > 1)
        {
            result = device->CreateTexture2D(
                &single_sample_description, nullptr, &resolved);
            if (SUCCEEDED(result))
            {
                context->ResolveSubresource(
                    resolved, 0, back_buffer, 0, source_description.Format);
                copy_source = resolved;
            }
        }

        ID3D11Texture2D *staging = nullptr;
        D3D11_TEXTURE2D_DESC staging_description =
            single_sample_description;
        staging_description.Usage = D3D11_USAGE_STAGING;
        staging_description.CPUAccessFlags = D3D11_CPU_ACCESS_READ;

        if (SUCCEEDED(result))
        {
            result = device->CreateTexture2D(
                &staging_description, nullptr, &staging);
        }
        if (SUCCEEDED(result))
        {
            context->CopyResource(staging, copy_source);

            D3D11_MAPPED_SUBRESOURCE mapped{};
            result = context->Map(staging, 0, D3D11_MAP_READ, 0, &mapped);
            if (SUCCEEDED(result))
            {
                SYSTEMTIME time{};
                GetSystemTime(&time);
                wchar_t snapshot_file_name[160]{};
                swprintf_s(
                    snapshot_file_name,
                    L"snapshot_%lu_%04u%02u%02u_%02u%02u%02u_%03u_%llu.bmp",
                    GetCurrentProcessId(),
                    time.wYear,
                    time.wMonth,
                    time.wDay,
                    time.wHour,
                    time.wMinute,
                    time.wSecond,
                    time.wMilliseconds,
                    static_cast<unsigned long long>(
                        g_snapshot_sequence.fetch_add(
                            1, std::memory_order_relaxed)));
                const std::wstring snapshot_path =
                    std::wstring(g_control_directory) + L"\\" +
                    snapshot_file_name;
                if (snapshot_path.size() >= ARRAYSIZE(g_snapshot_path))
                {
                    result = E_INVALIDARG;
                }
                else
                {
                    wcscpy_s(g_snapshot_path, snapshot_path.c_str());
                }

                const bool wrote = SUCCEEDED(result) && WriteSnapshotBmp(
                                                            mapped, staging_description, g_snapshot_path);
                context->Unmap(staging, 0);
                result = wrote ? S_OK : E_FAIL;
            }
        }

        if (staging != nullptr)
        {
            staging->Release();
        }
        if (resolved != nullptr)
        {
            resolved->Release();
        }
        back_buffer->Release();
        context->Release();
        device->Release();

        return SUCCEEDED(result);
    }

    template <typename T>
    void ReleaseRecorderObject(T *&object)
    {
        if (object != nullptr)
        {
            object->Release();
            object = nullptr;
        }
    }

    void CloseEncoder()
    {
        if (g_ffmpeg_stdin != INVALID_HANDLE_VALUE)
        {
            CloseHandle(g_ffmpeg_stdin);
            g_ffmpeg_stdin = INVALID_HANDLE_VALUE;
        }
        if (g_ffmpeg_process != nullptr)
        {
            WaitForSingleObject(g_ffmpeg_process, 15000);
            CloseHandle(g_ffmpeg_process);
            g_ffmpeg_process = nullptr;
        }
    }

    void ReleaseRecorderResources()
    {
        for (UINT slot = 0; slot < kReadbackSlots; ++slot)
        {
            for (UINT plane = 0; plane < kOutputPlanes; ++plane)
            {
                ReleaseRecorderObject(g_output_staging[slot][plane]);
            }
        }
        for (UINT plane = 0; plane < kOutputPlanes; ++plane)
        {
            ReleaseRecorderObject(g_output_uavs[plane]);
            ReleaseRecorderObject(g_output_textures[plane]);
        }
        ReleaseRecorderObject(g_finish_buffer);
        ReleaseRecorderObject(g_weight_buffer);
        ReleaseRecorderObject(g_finish_shader);
        ReleaseRecorderObject(g_accum_shader);
        ReleaseRecorderObject(g_accum_srv);
        ReleaseRecorderObject(g_sample_srv);
        ReleaseRecorderObject(g_sample_texture);
        ReleaseRecorderObject(g_accum_uav);
        ReleaseRecorderObject(g_accum_texture);
        ReleaseRecorderObject(g_record_context);
        ReleaseRecorderObject(g_record_device);
        g_record_width = 0;
        g_record_height = 0;
        g_record_source_format = DXGI_FORMAT_UNKNOWN;
        g_sample_in_frame = 0;
        g_output_plane_count = 0;
        g_readback_write_index = 0;
        g_readback_read_index = 0;
        g_readback_pending = 0;
        g_frame_readback_buffer.clear();
        g_frame_readback_bytes = 0;
        g_source_srv_decodes_srgb = false;
    }

    bool ReadCaptureConfig()
    {
        const std::wstring path =
            std::wstring(g_control_directory) + L"\\capture_config_" +
            std::to_wstring(GetCurrentProcessId()) + L".bin";
        HANDLE file = CreateFileW(
            path.c_str(),
            GENERIC_READ,
            FILE_SHARE_READ,
            nullptr,
            OPEN_EXISTING,
            FILE_ATTRIBUTE_NORMAL,
            nullptr);
        if (file == INVALID_HANDLE_VALUE)
        {
            return false;
        }
        CaptureConfig config{};
        DWORD read = 0;
        const bool success =
            ReadFile(file, &config, sizeof(config), &read, nullptr) != FALSE &&
            read == sizeof(config);
        CloseHandle(file);
        if (!success ||
            memcmp(config.magic, "SRFC", 4) != 0 ||
            config.version != 3 ||
            config.source_fps == 0 ||
            config.output_fps == 0 ||
            config.source_fps % config.output_fps != 0 ||
            !(config.exposure > 0.0f && config.exposure <= 1.0f) ||
            config.encoder < kEncoderDnxhr ||
            config.encoder > kEncoderYoutube)
        {
            return false;
        }
        const std::wstring ffmpeg_path =
            std::wstring(g_control_directory) + L"\\capture_ffmpeg_" +
            std::to_wstring(GetCurrentProcessId()) + L".txt";
        HANDLE ffmpeg_file = CreateFileW(
            ffmpeg_path.c_str(),
            GENERIC_READ,
            FILE_SHARE_READ,
            nullptr,
            OPEN_EXISTING,
            FILE_ATTRIBUTE_NORMAL,
            nullptr);
        if (ffmpeg_file == INVALID_HANDLE_VALUE)
        {
            return false;
        }
        LARGE_INTEGER ffmpeg_size{};
        if (!GetFileSizeEx(ffmpeg_file, &ffmpeg_size) ||
            ffmpeg_size.QuadPart <= 0 ||
            ffmpeg_size.QuadPart > 32760)
        {
            CloseHandle(ffmpeg_file);
            return false;
        }
        std::string ffmpeg_utf8(
            static_cast<std::size_t>(ffmpeg_size.QuadPart), '\0');
        DWORD ffmpeg_read = 0;
        const bool ffmpeg_read_ok =
            ReadFile(
                ffmpeg_file,
                ffmpeg_utf8.data(),
                static_cast<DWORD>(ffmpeg_utf8.size()),
                &ffmpeg_read,
                nullptr) != FALSE &&
            ffmpeg_read == ffmpeg_utf8.size();
        CloseHandle(ffmpeg_file);
        if (!ffmpeg_read_ok)
        {
            return false;
        }
        const int ffmpeg_chars = MultiByteToWideChar(
            CP_UTF8,
            MB_ERR_INVALID_CHARS,
            ffmpeg_utf8.data(),
            static_cast<int>(ffmpeg_utf8.size()),
            nullptr,
            0);
        if (ffmpeg_chars <= 0 ||
            ffmpeg_chars >= static_cast<int>(ARRAYSIZE(g_ffmpeg_path)))
        {
            return false;
        }
        MultiByteToWideChar(
            CP_UTF8,
            MB_ERR_INVALID_CHARS,
            ffmpeg_utf8.data(),
            static_cast<int>(ffmpeg_utf8.size()),
            g_ffmpeg_path,
            ffmpeg_chars);
        g_ffmpeg_path[ffmpeg_chars] = L'\0';
        if (GetFileAttributesW(g_ffmpeg_path) == INVALID_FILE_ATTRIBUTES)
        {
            return false;
        }

        const std::wstring output_control_path =
            std::wstring(g_control_directory) + L"\\capture_output_" +
            std::to_wstring(GetCurrentProcessId()) + L".txt";
        HANDLE output_file = CreateFileW(
            output_control_path.c_str(),
            GENERIC_READ,
            FILE_SHARE_READ,
            nullptr,
            OPEN_EXISTING,
            FILE_ATTRIBUTE_NORMAL,
            nullptr);
        if (output_file == INVALID_HANDLE_VALUE)
        {
            return false;
        }
        LARGE_INTEGER output_size{};
        if (!GetFileSizeEx(output_file, &output_size) ||
            output_size.QuadPart <= 0 ||
            output_size.QuadPart > 32760)
        {
            CloseHandle(output_file);
            return false;
        }
        std::string output_utf8(
            static_cast<std::size_t>(output_size.QuadPart), '\0');
        DWORD output_read = 0;
        const bool output_read_ok =
            ReadFile(
                output_file,
                output_utf8.data(),
                static_cast<DWORD>(output_utf8.size()),
                &output_read,
                nullptr) != FALSE &&
            output_read == output_utf8.size();
        CloseHandle(output_file);
        const int output_chars = output_read_ok
                                     ? MultiByteToWideChar(
                                           CP_UTF8,
                                           MB_ERR_INVALID_CHARS,
                                           output_utf8.data(),
                                           static_cast<int>(output_utf8.size()),
                                           nullptr,
                                           0)
                                     : 0;
        if (output_chars <= 0 ||
            output_chars >= static_cast<int>(ARRAYSIZE(g_output_directory)))
        {
            return false;
        }
        MultiByteToWideChar(
            CP_UTF8,
            MB_ERR_INVALID_CHARS,
            output_utf8.data(),
            static_cast<int>(output_utf8.size()),
            g_output_directory,
            output_chars);
        g_output_directory[output_chars] = L'\0';
        const DWORD output_attributes =
            GetFileAttributesW(g_output_directory);
        if (output_attributes == INVALID_FILE_ATTRIBUTES ||
            (output_attributes & FILE_ATTRIBUTE_DIRECTORY) == 0)
        {
            return false;
        }

        g_capture_config = config;
        g_samples_per_frame = config.source_fps / config.output_fps;
        g_exposure_samples = static_cast<UINT>(
            static_cast<float>(g_samples_per_frame) * config.exposure + 0.5f);
        if (g_exposure_samples < 1)
        {
            g_exposure_samples = 1;
        }
        if (g_exposure_samples > g_samples_per_frame)
        {
            g_exposure_samples = g_samples_per_frame;
        }
        return true;
    }

    bool LaunchEncoder(UINT width, UINT height)
    {
        SYSTEMTIME time{};
        GetSystemTime(&time);
        wchar_t name[256]{};
        const wchar_t *extension =
            g_capture_config.encoder == kEncoderDnxhr ? L"mov" : L"mp4";
        swprintf_s(
            name,
            L"gpu_capture_%lu_%04u%02u%02u_%02u%02u%02u.%ls",
            GetCurrentProcessId(),
            time.wYear,
            time.wMonth,
            time.wDay,
            time.wHour,
            time.wMinute,
            time.wSecond,
            extension);
        const std::wstring path =
            std::wstring(g_output_directory) + L"\\" + name;
        if (path.size() >= ARRAYSIZE(g_video_path))
        {
            return false;
        }
        wcscpy_s(g_video_path, path.c_str());

        SECURITY_ATTRIBUTES security{};
        security.nLength = sizeof(security);
        security.bInheritHandle = TRUE;
        HANDLE read_pipe = nullptr;
        HANDLE write_pipe = nullptr;
        if (!CreatePipe(&read_pipe, &write_pipe, &security, 4 * 1024 * 1024))
        {
            return false;
        }
        SetHandleInformation(write_pipe, HANDLE_FLAG_INHERIT, 0);

        HANDLE null_output = CreateFileW(
            L"NUL",
            GENERIC_WRITE,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            &security,
            OPEN_EXISTING,
            FILE_ATTRIBUTE_NORMAL,
            nullptr);

        std::wostringstream command;
        const wchar_t *input_pixel_format =
            g_capture_config.encoder == kEncoderDnxhr
                ? L"yuv422p"
                : L"yuv420p";
        command
            << L"\"" << g_ffmpeg_path
            << L"\" -hide_banner -loglevel warning -y "
            << L"-f rawvideo -pixel_format " << input_pixel_format
            << L" -video_size "
            << width << L"x" << height
            << L" -framerate " << g_capture_config.output_fps
            << L" -i pipe:0 -an ";
        if (g_capture_config.encoder == kEncoderDnxhr)
        {
            command
                << L"-c:v dnxhd -profile:v dnxhr_hq -pix_fmt yuv422p "
                << L"-color_range tv -colorspace bt709 "
                << L"-color_primaries bt709 -color_trc bt709 ";
        }
        else
        {
            command
                << L"-c:v libx264 -preset fast -crf 10 -profile:v high "
                << L"-pix_fmt yuv420p -color_range tv -colorspace bt709 "
                << L"-color_primaries bt709 -color_trc bt709 "
                << L"-movflags +faststart ";
        }
        command << L"\"" << path << L"\"";
        std::wstring mutable_command = command.str();

        STARTUPINFOW startup{};
        startup.cb = sizeof(startup);
        startup.dwFlags = STARTF_USESTDHANDLES;
        startup.hStdInput = read_pipe;
        startup.hStdOutput =
            null_output != INVALID_HANDLE_VALUE ? null_output : GetStdHandle(STD_OUTPUT_HANDLE);
        startup.hStdError = startup.hStdOutput;
        PROCESS_INFORMATION process{};
        const BOOL created = CreateProcessW(
            g_ffmpeg_path,
            mutable_command.data(),
            nullptr,
            nullptr,
            TRUE,
            CREATE_NO_WINDOW,
            nullptr,
            nullptr,
            &startup,
            &process);
        CloseHandle(read_pipe);
        if (null_output != INVALID_HANDLE_VALUE)
        {
            CloseHandle(null_output);
        }
        if (!created)
        {
            CloseHandle(write_pipe);
            return false;
        }
        CloseHandle(process.hThread);
        g_ffmpeg_stdin = write_pipe;
        g_ffmpeg_process = process.hProcess;
        return true;
    }

    bool CompileComputeShader(
        ID3D11Device *device,
        const char *source,
        const char *shader_name,
        ID3D11ComputeShader **output)
    {
        ID3DBlob *code = nullptr;
        ID3DBlob *errors = nullptr;
        const HRESULT compiled = D3DCompile(
            source,
            std::strlen(source),
            shader_name,
            nullptr,
            nullptr,
            "main",
            "cs_5_0",
            D3DCOMPILE_OPTIMIZATION_LEVEL3,
            0,
            &code,
            &errors);

        if (errors != nullptr)
        {
            std::string message(
                static_cast<const char *>(errors->GetBufferPointer()),
                errors->GetBufferSize());
            while (!message.empty() && message.back() == '\0')
            {
                message.pop_back();
            }
            AppendEvent(
                "\"event\":\"shader_compile_message\","
                "\"shader\":\"" +
                JsonEscape(shader_name != nullptr ? shader_name : "unknown") +
                "\","
                "\"hresult\":" +
                std::to_string(static_cast<LONG>(compiled)) + ","
                                                              "\"message\":\"" +
                JsonEscape(message) + "\"");
            errors->Release();
        }
        if (FAILED(compiled) || code == nullptr)
        {
            return false;
        }

        const HRESULT created = device->CreateComputeShader(
            code->GetBufferPointer(),
            code->GetBufferSize(),
            nullptr,
            output);
        code->Release();
        if (FAILED(created))
        {
            AppendEvent(
                "\"event\":\"shader_create_failed\","
                "\"shader\":\"" +
                JsonEscape(shader_name != nullptr ? shader_name : "unknown") +
                "\","
                "\"hresult\":" +
                std::to_string(static_cast<LONG>(created)));
            return false;
        }
        return true;
    }

    bool InitializeRecorder(
        IDXGISwapChain *swap_chain,
        ID3D11Texture2D *back_buffer)
    {
        D3D11_TEXTURE2D_DESC source{};
        back_buffer->GetDesc(&source);
        if (source.SampleDesc.Count != 1 ||
            !IsSupportedRecorderFormat(source.Format))
        {
            return false;
        }
        if (FAILED(swap_chain->GetDevice(
                __uuidof(ID3D11Device),
                reinterpret_cast<void **>(&g_record_device))))
        {
            return false;
        }
        g_record_device->GetImmediateContext(&g_record_context);
        g_record_width = source.Width;
        g_record_height = source.Height;
        g_record_source_format = source.Format;
        g_source_srv_decodes_srgb = IsSrgbFormat(source.Format);

        D3D11_TEXTURE2D_DESC sample = source;
        sample.Usage = D3D11_USAGE_DEFAULT;
        sample.BindFlags = D3D11_BIND_SHADER_RESOURCE;
        sample.CPUAccessFlags = 0;
        sample.MiscFlags = 0;
        if (FAILED(g_record_device->CreateTexture2D(
                &sample, nullptr, &g_sample_texture)) ||
            FAILED(g_record_device->CreateShaderResourceView(
                g_sample_texture, nullptr, &g_sample_srv)))
        {
            return false;
        }

        D3D11_TEXTURE2D_DESC accum{};
        accum.Width = source.Width;
        accum.Height = source.Height;
        accum.MipLevels = 1;
        accum.ArraySize = 1;
        accum.Format = DXGI_FORMAT_R32G32B32A32_FLOAT;
        accum.SampleDesc.Count = 1;
        accum.Usage = D3D11_USAGE_DEFAULT;
        accum.BindFlags =
            D3D11_BIND_UNORDERED_ACCESS |
            D3D11_BIND_SHADER_RESOURCE;
        if (FAILED(g_record_device->CreateTexture2D(
                &accum, nullptr, &g_accum_texture)) ||
            FAILED(g_record_device->CreateUnorderedAccessView(
                g_accum_texture, nullptr, &g_accum_uav)) ||
            FAILED(g_record_device->CreateShaderResourceView(
                g_accum_texture, nullptr, &g_accum_srv)))
        {
            return false;
        }

        const bool yuv420 =
            g_capture_config.encoder == kEncoderYoutube;
        if ((source.Width & 1U) != 0 ||
            (yuv420 && (source.Height & 1U) != 0))
        {
            return false;
        }

        g_output_plane_count = 3;
        g_frame_readback_bytes = 0;
        for (UINT plane = 0; plane < g_output_plane_count; ++plane)
        {
            D3D11_TEXTURE2D_DESC output{};
            output.Width =
                plane > 0 ? source.Width / 2 : source.Width;
            output.Height =
                plane > 0 && yuv420
                    ? source.Height / 2
                    : source.Height;
            output.MipLevels = 1;
            output.ArraySize = 1;
            output.Format = DXGI_FORMAT_R8_UINT;
            output.SampleDesc.Count = 1;
            output.Usage = D3D11_USAGE_DEFAULT;
            output.BindFlags = D3D11_BIND_UNORDERED_ACCESS;
            if (FAILED(g_record_device->CreateTexture2D(
                    &output, nullptr, &g_output_textures[plane])) ||
                FAILED(g_record_device->CreateUnorderedAccessView(
                    g_output_textures[plane],
                    nullptr,
                    &g_output_uavs[plane])))
            {
                return false;
            }

            const std::size_t plane_bytes =
                static_cast<std::size_t>(output.Width) * output.Height;
            if (plane_bytes >
                (std::numeric_limits<std::size_t>::max)() -
                    g_frame_readback_bytes)
            {
                return false;
            }
            g_frame_readback_bytes += plane_bytes;

            output.Usage = D3D11_USAGE_STAGING;
            output.BindFlags = 0;
            output.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
            for (UINT slot = 0; slot < kReadbackSlots; ++slot)
            {
                if (FAILED(g_record_device->CreateTexture2D(
                        &output,
                        nullptr,
                        &g_output_staging[slot][plane])))
                {
                    return false;
                }
            }
        }

        if (g_frame_readback_bytes == 0 ||
            g_frame_readback_bytes > MAXDWORD)
        {
            return false;
        }
        g_frame_readback_buffer.resize(g_frame_readback_bytes);

        struct AccumConstants
        {
            float weight;
            std::uint32_t source_is_srgb;
            float padding[2];
        };
        const AccumConstants accum_constants{
            1.0f / static_cast<float>(g_exposure_samples),
            g_source_srv_decodes_srgb ? 1U : 0U,
            {0.0f, 0.0f}};

        struct FinishConstants
        {
            std::uint32_t chroma_y_shift;
            std::uint32_t source_is_srgb;
            std::uint32_t padding[2];
        };
        const FinishConstants finish_constants{
            g_capture_config.encoder == kEncoderDnxhr ? 0U : 1U,
            g_source_srv_decodes_srgb ? 1U : 0U,
            {0U, 0U}};

        D3D11_BUFFER_DESC constant{};
        constant.ByteWidth = 16;
        constant.Usage = D3D11_USAGE_IMMUTABLE;
        constant.BindFlags = D3D11_BIND_CONSTANT_BUFFER;
        constant.CPUAccessFlags = 0;

        D3D11_SUBRESOURCE_DATA accum_initial{};
        accum_initial.pSysMem = &accum_constants;
        D3D11_SUBRESOURCE_DATA finish_initial{};
        finish_initial.pSysMem = &finish_constants;
        if (FAILED(g_record_device->CreateBuffer(
                &constant, &accum_initial, &g_weight_buffer)) ||
            FAILED(g_record_device->CreateBuffer(
                &constant, &finish_initial, &g_finish_buffer)))
        {
            return false;
        }

        // SourceDemoRender treats ordinary UNORM backbuffers as gamma-encoded
        // display RGB and uses a 2.2 power curve around motion accumulation.
        // An _SRGB SRV is already decoded to linear by Direct3D, so the shader
        // skips the extra decode for those formats and uses the matching sRGB
        // output transfer function when producing video RGB.
        static const char accumulate_shader[] =
            "cbuffer C:register(b0){float weight;uint source_is_srgb;float2 pad;}"
            "Texture2D<float4> src:register(t0);"
            "RWTexture2D<float4> dst:register(u0);"
            "float3 decode_rgb(float3 v){"
            "v=max(v,0.0);"
            "return source_is_srgb!=0?v:pow(v,2.2);"
            "}"
            "[numthreads(8,8,1)]void main(uint3 p:SV_DispatchThreadID){"
            "uint w,h;dst.GetDimensions(w,h);if(p.x>=w||p.y>=h)return;"
            "float4 v=src.Load(int3(p.xy,0));"
            "dst[p.xy]+=float4(decode_rgb(v.rgb)*weight,v.a*weight);}";

        static const char finish_yuv_shader[] =
            "cbuffer F:register(b0){uint chroma_y_shift;uint source_is_srgb;uint2 pad;}"
            "Texture2D<float4> src:register(t0);"
            "RWTexture2D<uint> ydst:register(u0);"
            "RWTexture2D<uint> udst:register(u1);"
            "RWTexture2D<uint> vdst:register(u2);"
            "float3 linear_to_srgb(float3 v){"
            "v=max(v,0.0);"
            "float3 low=v*12.92;"
            "float3 high=1.055*pow(v,1.0/2.4)-0.055;"
            "float3 cutoff=float3(0.0031308,0.0031308,0.0031308);"
            "return lerp(high,low,1.0-step(cutoff,v));"
            "}"
            "float3 encode_rgb(float3 v){"
            "v=max(v,0.0);"
            "return source_is_srgb!=0?linear_to_srgb(v):pow(v,1.0/2.2);"
            "}"
            "float3 gamma_at(uint2 p){return encode_rgb(src.Load(int3(p,0)).rgb);}"
            "uint3 to_yuv(float3 rgb){"
            "rgb=saturate(rgb);"
            "float y=16.0+219.0*dot(rgb,float3(0.2126,0.7152,0.0722));"
            "float u=128.0+224.0*dot(rgb,float3(-0.114572,-0.385428,0.5));"
            "float v=128.0+224.0*dot(rgb,float3(0.5,-0.454153,-0.045847));"
            "return uint3(clamp(round(float3(y,u,v)),0.0,255.0));}"
            "[numthreads(8,8,1)]void main(uint3 p:SV_DispatchThreadID){"
            "uint yw,yh;ydst.GetDimensions(yw,yh);"
            "if(p.x<yw&&p.y<yh)ydst[p.xy]=to_yuv(gamma_at(p.xy)).x;"
            "uint cw,ch;udst.GetDimensions(cw,ch);"
            "if(p.x>=cw||p.y>=ch)return;"
            "uint sy=1u<<chroma_y_shift;float3 sum=0.0;"
            "[loop]for(uint yy=0;yy<sy;++yy){"
            "sum+=gamma_at(uint2(p.x*2,p.y*sy+yy));"
            "sum+=gamma_at(uint2(p.x*2+1,p.y*sy+yy));}"
            "uint3 c=to_yuv(sum/(2.0*sy));"
            "udst[p.xy]=c.y;vdst[p.xy]=c.z;}";

        if (!CompileComputeShader(
                g_record_device,
                accumulate_shader,
                "capture_accumulate",
                &g_accum_shader) ||
            !CompileComputeShader(
                g_record_device,
                finish_yuv_shader,
                "capture_finish_bt709",
                &g_finish_shader) ||
            !LaunchEncoder(source.Width, source.Height))
        {
            return false;
        }

        const float clear[4] = {0, 0, 0, 0};
        g_record_context->ClearUnorderedAccessViewFloat(g_accum_uav, clear);

        AppendEvent(
            "\"event\":\"recorder_initialized\","
            "\"source_format\":\"" +
            std::string(FormatName(source.Format)) + "\","
                                                     "\"motion_accumulation\":\"linear\","
                                                     "\"input_transfer\":\"" +
            std::string(
                g_source_srv_decodes_srgb
                    ? "d3d_srgb_decode"
                    : "source_demo_render_gamma_2_2") +
            "\","
            "\"video_matrix\":\"bt709\","
            "\"video_range\":\"limited\","
            "\"chroma_filter\":\"box_average\","
            "\"ffmpeg_write_mode\":\"contiguous_frame\"");
        return true;
    }

    bool DrainOneCompletedFrame()
    {
        if (g_readback_pending == 0)
        {
            return true;
        }
        if (g_frame_readback_buffer.size() != g_frame_readback_bytes ||
            g_frame_readback_bytes == 0 ||
            g_frame_readback_bytes > MAXDWORD)
        {
            return false;
        }

        bool success = true;
        std::size_t output_offset = 0;
        const UINT slot = g_readback_read_index % kReadbackSlots;
        for (UINT plane = 0; plane < g_output_plane_count && success; ++plane)
        {
            D3D11_TEXTURE2D_DESC description{};
            g_output_staging[slot][plane]->GetDesc(&description);
            const std::size_t row_bytes = description.Width;
            const std::size_t plane_bytes =
                row_bytes * static_cast<std::size_t>(description.Height);
            if (plane_bytes > g_frame_readback_bytes - output_offset)
            {
                success = false;
                break;
            }

            D3D11_MAPPED_SUBRESOURCE mapped{};
            if (FAILED(g_record_context->Map(
                    g_output_staging[slot][plane],
                    0,
                    D3D11_MAP_READ,
                    0,
                    &mapped)))
            {
                success = false;
                break;
            }

            for (UINT row = 0; row < description.Height; ++row)
            {
                std::memcpy(
                    g_frame_readback_buffer.data() + output_offset +
                        static_cast<std::size_t>(row) * row_bytes,
                    static_cast<const BYTE *>(mapped.pData) +
                        static_cast<std::size_t>(row) * mapped.RowPitch,
                    row_bytes);
            }
            g_record_context->Unmap(g_output_staging[slot][plane], 0);
            output_offset += plane_bytes;
        }

        if (success && output_offset == g_frame_readback_bytes)
        {
            DWORD written = 0;
            success = WriteFile(
                          g_ffmpeg_stdin,
                          g_frame_readback_buffer.data(),
                          static_cast<DWORD>(g_frame_readback_bytes),
                          &written,
                          nullptr) != FALSE &&
                      written == static_cast<DWORD>(g_frame_readback_bytes);
        }
        else
        {
            success = false;
        }

        if (success)
        {
            ++g_readback_read_index;
            --g_readback_pending;
            g_capture_output_frames.fetch_add(1, std::memory_order_relaxed);
        }
        return success;
    }

    bool QueueCompletedFrame()
    {
        if (g_readback_pending == kReadbackSlots &&
            !DrainOneCompletedFrame())
        {
            return false;
        }
        const UINT slot = g_readback_write_index % kReadbackSlots;
        for (UINT plane = 0; plane < g_output_plane_count; ++plane)
        {
            g_record_context->CopyResource(
                g_output_staging[slot][plane],
                g_output_textures[plane]);
        }
        ++g_readback_write_index;
        ++g_readback_pending;
        if (g_readback_pending >= kReadbackSlots)
        {
            return DrainOneCompletedFrame();
        }
        return true;
    }

    bool DrainCompletedFrames()
    {
        while (g_readback_pending > 0)
        {
            if (!DrainOneCompletedFrame())
            {
                return false;
            }
        }
        return true;
    }

    bool ProcessRecordingSample(IDXGISwapChain *swap_chain)
    {
        IDXGISwapChain3 *swap_chain3 = nullptr;
        UINT index = 0;
        if (SUCCEEDED(swap_chain->QueryInterface(
                __uuidof(IDXGISwapChain3),
                reinterpret_cast<void **>(&swap_chain3))))
        {
            index = swap_chain3->GetCurrentBackBufferIndex();
            swap_chain3->Release();
        }
        ID3D11Texture2D *back_buffer = nullptr;
        if (FAILED(swap_chain->GetBuffer(
                index,
                __uuidof(ID3D11Texture2D),
                reinterpret_cast<void **>(&back_buffer))))
        {
            return false;
        }
        if (g_record_device == nullptr &&
            !InitializeRecorder(swap_chain, back_buffer))
        {
            back_buffer->Release();
            return false;
        }
        D3D11_TEXTURE2D_DESC desc{};
        back_buffer->GetDesc(&desc);
        if (desc.Width != g_record_width ||
            desc.Height != g_record_height ||
            desc.Format != g_record_source_format)
        {
            back_buffer->Release();
            return false;
        }
        g_record_context->CopyResource(g_sample_texture, back_buffer);
        back_buffer->Release();

        ID3D11ShaderResourceView *null_srv = nullptr;
        ID3D11UnorderedAccessView *null_uavs[kOutputPlanes]{};
        ID3D11Buffer *null_buffer = nullptr;

        const UINT exposure_start = g_samples_per_frame - g_exposure_samples;
        if (g_sample_in_frame >= exposure_start)
        {
            g_record_context->CSSetShader(g_accum_shader, nullptr, 0);
            g_record_context->CSSetShaderResources(0, 1, &g_sample_srv);
            g_record_context->CSSetConstantBuffers(0, 1, &g_weight_buffer);
            g_record_context->CSSetUnorderedAccessViews(
                0, 1, &g_accum_uav, nullptr);
            g_record_context->Dispatch(
                (g_record_width + 7) / 8,
                (g_record_height + 7) / 8,
                1);
            g_record_context->CSSetShaderResources(0, 1, &null_srv);
            g_record_context->CSSetUnorderedAccessViews(
                0, 1, null_uavs, nullptr);
            g_record_context->CSSetConstantBuffers(0, 1, &null_buffer);
            g_record_context->CSSetShader(nullptr, nullptr, 0);
        }
        ++g_sample_in_frame;
        g_capture_source_samples.fetch_add(1, std::memory_order_relaxed);

        if (g_sample_in_frame == g_samples_per_frame)
        {
            g_record_context->CSSetShaderResources(0, 1, &null_srv);
            g_record_context->CSSetUnorderedAccessViews(
                0, kOutputPlanes, null_uavs, nullptr);
            g_record_context->CSSetShader(g_finish_shader, nullptr, 0);
            g_record_context->CSSetShaderResources(0, 1, &g_accum_srv);
            g_record_context->CSSetConstantBuffers(0, 1, &g_finish_buffer);
            g_record_context->CSSetUnorderedAccessViews(
                0, g_output_plane_count, g_output_uavs, nullptr);
            g_record_context->Dispatch(
                (g_record_width + 7) / 8,
                (g_record_height + 7) / 8,
                1);
            g_record_context->CSSetShaderResources(0, 1, &null_srv);
            g_record_context->CSSetUnorderedAccessViews(
                0, kOutputPlanes, null_uavs, nullptr);
            g_record_context->CSSetConstantBuffers(0, 1, &null_buffer);
            g_record_context->CSSetShader(nullptr, nullptr, 0);

            if (!QueueCompletedFrame())
            {
                return false;
            }
            const float clear[4] = {0, 0, 0, 0};
            g_record_context->ClearUnorderedAccessViewFloat(g_accum_uav, clear);
            g_sample_in_frame = 0;
        }
        return true;
    }

    bool PreparePresent(
        IDXGISwapChain *swap_chain,
        UINT sync_interval,
        UINT flags)
    {
        ConsiderSwapChainCandidate(swap_chain);

        if (g_selected_swap_chain.load(std::memory_order_acquire) != swap_chain)
        {
            return false;
        }

        g_last_sync_interval.store(sync_interval, std::memory_order_relaxed);
        g_last_present_flags.store(flags, std::memory_order_relaxed);

        const bool test_only = (flags & DXGI_PRESENT_TEST) != 0;
        if (!test_only &&
            g_snapshot_requested.exchange(false, std::memory_order_acq_rel))
        {
            g_snapshot_result.store(
                CaptureSnapshot(swap_chain) ? 1 : -1,
                std::memory_order_release);
        }
        if (!test_only)
        {
            const LONG remaining =
                g_pair_remaining.load(std::memory_order_acquire);
            if (remaining > 0)
            {
                const bool captured = CaptureSnapshot(swap_chain);
                if (!captured)
                {
                    g_pair_remaining.store(0, std::memory_order_release);
                    g_pair_result.store(-1, std::memory_order_release);
                }
                else
                {
                    const std::size_t index = remaining == 2 ? 0 : 1;
                    wcscpy_s(g_pair_paths[index], g_snapshot_path);
                    const LONG after =
                        g_pair_remaining.fetch_sub(1, std::memory_order_acq_rel) - 1;
                    if (after == 0)
                    {
                        g_pair_result.store(1, std::memory_order_release);
                    }
                }
            }
        }
        if (!test_only &&
            g_capture_armed.load(std::memory_order_acquire))
        {
            bool should_sample = true;
            if (g_capture_engine_sync.load(std::memory_order_acquire))
            {
                const std::uint64_t generation =
                    g_engine_render_ends.load(std::memory_order_acquire);
                std::uint64_t sampled =
                    g_last_sampled_engine_render_end.load(
                        std::memory_order_relaxed);
                should_sample = generation > sampled;
                if (should_sample)
                {
                    while (!g_last_sampled_engine_render_end.compare_exchange_weak(
                        sampled,
                        generation,
                        std::memory_order_acq_rel,
                        std::memory_order_relaxed))
                    {
                        if (generation <= sampled)
                        {
                            should_sample = false;
                            break;
                        }
                    }
                    if (should_sample && generation > sampled + 1)
                    {
                        g_missed_engine_render_ends.fetch_add(
                            generation - sampled - 1,
                            std::memory_order_relaxed);
                    }
                }
            }
            AcquireSRWLockExclusive(&g_recorder_lock);
            const bool still_armed =
                g_capture_armed.load(std::memory_order_acquire);
            const bool recorded =
                !still_armed ||
                !should_sample ||
                ProcessRecordingSample(swap_chain);
            if (!recorded)
            {
                g_capture_failed.store(true, std::memory_order_release);
                g_capture_ever_failed.store(true, std::memory_order_release);
                g_capture_armed.store(false, std::memory_order_release);
            }
            if (g_capture_finalize_requested.exchange(
                    false, std::memory_order_acq_rel))
            {
                if (!DrainCompletedFrames())
                {
                    g_capture_failed.store(true, std::memory_order_release);
                    g_capture_ever_failed.store(
                        true, std::memory_order_release);
                }
                g_capture_armed.store(false, std::memory_order_release);
            }
            ReleaseSRWLockExclusive(&g_recorder_lock);
        }
        return !test_only;
    }

    void CommitSuccessfulPresent(IDXGISwapChain *swap_chain)
    {
        if (g_selected_swap_chain.load(std::memory_order_acquire) != swap_chain)
        {
            return;
        }

        LARGE_INTEGER now{};
        QueryPerformanceCounter(&now);
        const std::uint64_t qpc = static_cast<std::uint64_t>(now.QuadPart);

        std::uint64_t expected = 0;
        g_first_present_qpc.compare_exchange_strong(
            expected, qpc, std::memory_order_relaxed);
        g_last_present_qpc.store(qpc, std::memory_order_release);
        g_total_presents.fetch_add(1, std::memory_order_relaxed);
    }

    HRESULT STDMETHODCALLTYPE HookPresent(
        IDXGISwapChain *swap_chain,
        UINT sync_interval,
        UINT flags) noexcept
    {
        PresentRecursionScope recursion;
        bool should_commit = false;

        if (recursion.outermost() &&
            g_accept_callbacks.load(std::memory_order_acquire))
        {
            try
            {
                should_commit = PreparePresent(
                    swap_chain, sync_interval, flags);
            }
            catch (...)
            {
                g_snapshot_result.store(-2, std::memory_order_release);
            }
        }

        HRESULT result = E_UNEXPECTED;
        try
        {
            result = g_original_present(swap_chain, sync_interval, flags);
        }
        catch (...)
        {
            return E_UNEXPECTED;
        }

        if (recursion.outermost())
        {
            g_last_present_result.store(result, std::memory_order_relaxed);
            if (should_commit && SUCCEEDED(result))
            {
                g_present_calls.fetch_add(1, std::memory_order_relaxed);
                CommitSuccessfulPresent(swap_chain);
            }
        }
        return result;
    }

    HRESULT STDMETHODCALLTYPE HookPresent1(
        IDXGISwapChain1 *swap_chain,
        UINT sync_interval,
        UINT flags,
        const DXGI_PRESENT_PARAMETERS *parameters) noexcept
    {
        PresentRecursionScope recursion;
        bool should_commit = false;

        if (recursion.outermost() &&
            g_accept_callbacks.load(std::memory_order_acquire))
        {
            try
            {
                should_commit = PreparePresent(
                    swap_chain, sync_interval, flags);
            }
            catch (...)
            {
                g_snapshot_result.store(-2, std::memory_order_release);
            }
        }

        HRESULT result = E_UNEXPECTED;
        try
        {
            result = g_original_present1(
                swap_chain, sync_interval, flags, parameters);
        }
        catch (...)
        {
            return E_UNEXPECTED;
        }

        if (recursion.outermost())
        {
            g_last_present_result.store(result, std::memory_order_relaxed);
            if (should_commit && SUCCEEDED(result))
            {
                g_present1_calls.fetch_add(1, std::memory_order_relaxed);
                CommitSuccessfulPresent(swap_chain);
            }
        }
        return result;
    }

    HRESULT STDMETHODCALLTYPE HookResizeBuffers(
        IDXGISwapChain *swap_chain,
        UINT buffer_count,
        UINT width,
        UINT height,
        DXGI_FORMAT new_format,
        UINT swap_chain_flags) noexcept
    {
        const bool selected =
            g_selected_swap_chain.load(std::memory_order_acquire) == swap_chain;
        if (selected &&
            g_accept_callbacks.load(std::memory_order_acquire))
        {
            g_resize_count.fetch_add(1, std::memory_order_relaxed);
        }

        HRESULT result = E_UNEXPECTED;
        try
        {
            result = g_original_resize_buffers(
                swap_chain,
                buffer_count,
                width,
                height,
                new_format,
                swap_chain_flags);
        }
        catch (...)
        {
            return E_UNEXPECTED;
        }

        if (SUCCEEDED(result) &&
            g_accept_callbacks.load(std::memory_order_acquire))
        {
            try
            {
                SwapChainInfo info{};
                if (InspectSwapChain(swap_chain, &info))
                {
                    bool applied_to_selection = false;
                    AcquireSRWLockExclusive(&g_selection_lock);
                    if (g_selected_swap_chain.load(
                            std::memory_order_acquire) == swap_chain)
                    {
                        ApplySelectedSwapChain(swap_chain, info);
                        applied_to_selection = true;
                    }
                    ReleaseSRWLockExclusive(&g_selection_lock);

                    if (!applied_to_selection)
                    {
                        ConsiderSwapChainCandidate(swap_chain, true);
                    }
                }
            }
            catch (...)
            {
            }
        }
        return result;
    }

    LRESULT CALLBACK ProbeWindowProc(
        HWND window,
        UINT message,
        WPARAM wparam,
        LPARAM lparam)
    {
        return DefWindowProcW(window, message, wparam, lparam);
    }

    bool CreateDummySwapChain(
        HWND *output_window,
        IDXGISwapChain **output_swap_chain)
    {
        wchar_t class_name[128]{};
        swprintf_s(
            class_name,
            L"SourceRenderFlowCaptureProbe_%lu",
            GetCurrentProcessId());

        WNDCLASSEXW window_class{};
        window_class.cbSize = sizeof(window_class);
        window_class.lpfnWndProc = ProbeWindowProc;
        window_class.hInstance = g_module;
        window_class.lpszClassName = class_name;

        if (RegisterClassExW(&window_class) == 0 &&
            GetLastError() != ERROR_CLASS_ALREADY_EXISTS)
        {
            return false;
        }

        HWND window = CreateWindowExW(
            0,
            class_name,
            L"SourceRenderFlow capture probe",
            WS_OVERLAPPEDWINDOW,
            0,
            0,
            2,
            2,
            nullptr,
            nullptr,
            g_module,
            nullptr);
        if (window == nullptr)
        {
            UnregisterClassW(class_name, g_module);
            return false;
        }

        DXGI_SWAP_CHAIN_DESC description{};
        description.BufferDesc.Width = 2;
        description.BufferDesc.Height = 2;
        description.BufferDesc.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
        description.SampleDesc.Count = 1;
        description.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT;
        description.BufferCount = 2;
        description.OutputWindow = window;
        description.Windowed = TRUE;
        description.SwapEffect = DXGI_SWAP_EFFECT_DISCARD;

        const D3D_FEATURE_LEVEL requested_levels[] = {
            D3D_FEATURE_LEVEL_11_1,
            D3D_FEATURE_LEVEL_11_0,
            D3D_FEATURE_LEVEL_10_1,
            D3D_FEATURE_LEVEL_10_0,
        };

        ID3D11Device *device = nullptr;
        ID3D11DeviceContext *context = nullptr;
        IDXGISwapChain *swap_chain = nullptr;
        D3D_FEATURE_LEVEL created_level{};

        HRESULT result = D3D11CreateDeviceAndSwapChain(
            nullptr,
            D3D_DRIVER_TYPE_HARDWARE,
            nullptr,
            0,
            requested_levels,
            ARRAYSIZE(requested_levels),
            D3D11_SDK_VERSION,
            &description,
            &swap_chain,
            &device,
            &created_level,
            &context);

        if (result == E_INVALIDARG)
        {
            result = D3D11CreateDeviceAndSwapChain(
                nullptr,
                D3D_DRIVER_TYPE_HARDWARE,
                nullptr,
                0,
                requested_levels + 1,
                ARRAYSIZE(requested_levels) - 1,
                D3D11_SDK_VERSION,
                &description,
                &swap_chain,
                &device,
                &created_level,
                &context);
        }

        if (context != nullptr)
        {
            context->Release();
        }
        if (device != nullptr)
        {
            device->Release();
        }

        if (FAILED(result))
        {
            DestroyWindow(window);
            UnregisterClassW(class_name, g_module);
            return false;
        }

        *output_window = window;
        *output_swap_chain = swap_chain;
        return true;
    }

    bool IsExecutableAddress(const void *address)
    {
        if (address == nullptr)
        {
            return false;
        }
        MEMORY_BASIC_INFORMATION information{};
        if (VirtualQuery(
                address, &information, sizeof(information)) !=
            sizeof(information))
        {
            return false;
        }
        if (information.State != MEM_COMMIT ||
            (information.Protect & (PAGE_GUARD | PAGE_NOACCESS)) != 0)
        {
            return false;
        }
        const DWORD protection = information.Protect & 0xff;
        return protection == PAGE_EXECUTE ||
               protection == PAGE_EXECUTE_READ ||
               protection == PAGE_EXECUTE_READWRITE ||
               protection == PAGE_EXECUTE_WRITECOPY;
    }
    std::string PointerToHex(const void *pointer)
    {
        std::ostringstream stream;
        stream << "0x"
               << std::hex
               << std::uppercase
               << reinterpret_cast<std::uintptr_t>(pointer);
        return stream.str();
    }

    std::string ModulePathFromAddress(const void *address)
    {
        if (address == nullptr)
        {
            return {};
        }

        HMODULE module = nullptr;
        const BOOL found = GetModuleHandleExW(
            GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS |
                GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
            reinterpret_cast<LPCWSTR>(address),
            &module);

        if (!found || module == nullptr)
        {
            return {};
        }

        wchar_t path[MAX_PATH]{};
        const DWORD length =
            GetModuleFileNameW(module, path, ARRAYSIZE(path));

        if (length == 0)
        {
            return {};
        }

        return WideToUtf8(path);
    }

    std::uintptr_t ModuleOffsetFromAddress(
        HMODULE module,
        const void *address)
    {
        if (module == nullptr || address == nullptr)
        {
            return 0;
        }

        const auto module_address =
            reinterpret_cast<std::uintptr_t>(module);
        const auto function_address =
            reinterpret_cast<std::uintptr_t>(address);

        if (function_address < module_address)
        {
            return 0;
        }

        return function_address - module_address;
    }
    void __fastcall HookFrameStageNotify(void *client, int stage)
    {
        // Preserve Momentum's original FrameStageNotify behavior.
        if (g_original_frame_stage_notify != nullptr)
        {
            g_original_frame_stage_notify(client, stage);
        }

        // Publish one completed engine-rendered frame for the Present hook.
        if (stage == kFrameRenderEnd)
        {
            g_engine_render_ends.fetch_add(
                1,
                std::memory_order_release);
        }
    }
    bool LogClientVtable()
    {
        HMODULE client_module = GetModuleHandleW(L"client.dll");
        if (client_module == nullptr)
        {
            AppendEvent(
                "\"event\":\"client_vtable_diagnostic_failed\","
                "\"reason\":\"client.dll is not loaded\"");
            return false;
        }

        auto create_interface = reinterpret_cast<CreateInterfaceFn>(
            GetProcAddress(client_module, "CreateInterface"));

        if (create_interface == nullptr)
        {
            AppendEvent(
                "\"event\":\"client_vtable_diagnostic_failed\","
                "\"reason\":\"CreateInterface is unavailable\"");
            return false;
        }

        int return_code = 0;
        void *client = create_interface("VClient018", &return_code);

        if (client == nullptr)
        {
            AppendEvent(
                "\"event\":\"client_vtable_diagnostic_failed\","
                "\"reason\":\"VClient018 is unavailable\","
                "\"return_code\":" +
                std::to_string(return_code));
            return false;
        }

        void **vtable = *reinterpret_cast<void ***>(client);
        if (vtable == nullptr)
        {
            AppendEvent(
                "\"event\":\"client_vtable_diagnostic_failed\","
                "\"reason\":\"VClient018 has no vtable\"");
            return false;
        }

        AppendEvent(
            "\"event\":\"client_vtable_diagnostic_started\","
            "\"interface\":\"VClient018\","
            "\"interface_address\":\"" +
            PointerToHex(client) + "\","
                                   "\"vtable_address\":\"" +
            PointerToHex(vtable) + "\"");

        // The suspected FrameStageNotify area.
        constexpr std::size_t first_index = 30;
        constexpr std::size_t last_index = 42;

        for (std::size_t index = first_index;
             index <= last_index;
             ++index)
        {
            const void *target = vtable[index];
            const std::uintptr_t offset =
                ModuleOffsetFromAddress(client_module, target);

            std::ostringstream offset_stream;
            offset_stream << "0x"
                          << std::hex
                          << std::uppercase
                          << offset;

            AppendEvent(
                "\"event\":\"client_vtable_entry\","
                "\"interface\":\"VClient018\","
                "\"index\":" +
                std::to_string(index) + ","
                                        "\"address\":\"" +
                PointerToHex(target) + "\","
                                       "\"client_offset\":\"" +
                offset_stream.str() + "\","
                                      "\"executable\":" +
                std::string(
                    IsExecutableAddress(target)
                        ? "true"
                        : "false") +
                ","
                "\"module\":\"" +
                JsonEscape(ModulePathFromAddress(target)) +
                "\"");
        }

        AppendEvent(
            "\"event\":\"client_vtable_diagnostic_finished\","
            "\"first_index\":" +
            std::to_string(first_index) + ","
                                          "\"last_index\":" +
            std::to_string(last_index));

        return true;
    }
    bool TryCreateEngineFrameHook()
    {
        HMODULE client_module = GetModuleHandleW(L"client.dll");
        if (client_module == nullptr)
        {
            AppendEvent(
                "\"event\":\"engine_frame_hook_unavailable\","
                "\"reason\":\"client.dll is not loaded\"");
            return false;
        }
        auto create_interface = reinterpret_cast<CreateInterfaceFn>(
            GetProcAddress(client_module, "CreateInterface"));
        if (create_interface == nullptr)
        {
            AppendEvent(
                "\"event\":\"engine_frame_hook_unavailable\","
                "\"reason\":\"client.dll does not export CreateInterface\"");
            return false;
        }
        int return_code = 0;
        void *client = create_interface("VClient018", &return_code);
        if (client == nullptr)
        {
            AppendEvent(
                "\"event\":\"engine_frame_hook_unavailable\","
                "\"reason\":\"VClient018 is unavailable\","
                "\"return_code\":" +
                std::to_string(return_code));
            return false;
        }
        void **vtable = *reinterpret_cast<void ***>(client);
        if (vtable == nullptr)
        {
            AppendEvent(
                "\"event\":\"engine_frame_hook_unavailable\","
                "\"reason\":\"VClient018 has no vtable\"");
            return false;
        }
        g_frame_stage_notify_target =
            vtable[kFrameStageNotifyVtableIndex];
        if (!IsExecutableAddress(g_frame_stage_notify_target))
        {
            AppendEvent(
                "\"event\":\"engine_frame_hook_unavailable\","
                "\"reason\":\"VClient018 FrameStageNotify target is not executable\"");
            g_frame_stage_notify_target = nullptr;
            return false;
        }
        const MH_STATUS status = MH_CreateHook(
            g_frame_stage_notify_target,
            reinterpret_cast<void *>(&HookFrameStageNotify),
            reinterpret_cast<void **>(&g_original_frame_stage_notify));
        if (status != MH_OK)
        {
            AppendEvent(
                "\"event\":\"engine_frame_hook_unavailable\","
                "\"reason\":\"MinHook could not create FrameStageNotify hook\","
                "\"status\":" +
                std::to_string(status));
            g_frame_stage_notify_target = nullptr;
            g_original_frame_stage_notify = nullptr;
            return false;
        }
        g_frame_stage_hook_installed.store(true, std::memory_order_release);
        AppendEvent(
            "\"event\":\"engine_frame_hook_ready\","
            "\"interface\":\"VClient018\","
            "\"vtable_index\":" +
            std::to_string(kFrameStageNotifyVtableIndex) + "," +
            "\"render_end_stage\":" + std::to_string(kFrameRenderEnd));
        return true;
    }

    bool InstallHooks()
    {
        HWND dummy_window = nullptr;
        IDXGISwapChain *dummy_swap_chain = nullptr;
        if (!CreateDummySwapChain(&dummy_window, &dummy_swap_chain))
        {
            AppendEvent(
                "\"event\":\"error\","
                "\"stage\":\"dummy_swap_chain\","
                "\"message\":\"Could not create the D3D11 probe swap chain\"");
            return false;
        }

        void **vtable = *reinterpret_cast<void ***>(dummy_swap_chain);
        g_present_target = vtable[8];
        g_resize_buffers_target = vtable[13];

        IDXGISwapChain1 *dummy_swap_chain1 = nullptr;
        if (SUCCEEDED(dummy_swap_chain->QueryInterface(
                __uuidof(IDXGISwapChain1),
                reinterpret_cast<void **>(&dummy_swap_chain1))))
        {
            void **vtable1 = *reinterpret_cast<void ***>(dummy_swap_chain1);
            g_present1_target = vtable1[22];
            dummy_swap_chain1->Release();
        }

        wchar_t dummy_class_name[128]{};
        GetClassNameW(
            dummy_window,
            dummy_class_name,
            ARRAYSIZE(dummy_class_name));

        dummy_swap_chain->Release();
        DestroyWindow(dummy_window);
        if (dummy_class_name[0] != L'\0')
        {
            UnregisterClassW(dummy_class_name, g_module);
        }

        MH_STATUS status = MH_Initialize();
        if (status != MH_OK && status != MH_ERROR_ALREADY_INITIALIZED)
        {
            AppendEvent(
                "\"event\":\"error\","
                "\"stage\":\"minhook_initialize\","
                "\"status\":" +
                std::to_string(status));
            return false;
        }

        status = MH_CreateHook(
            g_present_target,
            reinterpret_cast<void *>(&HookPresent),
            reinterpret_cast<void **>(&g_original_present));
        if (status != MH_OK)
        {
            AppendEvent(
                "\"event\":\"error\","
                "\"stage\":\"hook_present\","
                "\"status\":" +
                std::to_string(status));
            MH_Uninitialize();
            return false;
        }

        status = MH_CreateHook(
            g_resize_buffers_target,
            reinterpret_cast<void *>(&HookResizeBuffers),
            reinterpret_cast<void **>(&g_original_resize_buffers));
        if (status != MH_OK)
        {
            AppendEvent(
                "\"event\":\"error\","
                "\"stage\":\"hook_resize_buffers\","
                "\"status\":" +
                std::to_string(status));
            MH_RemoveHook(g_present_target);
            MH_Uninitialize();
            return false;
        }

        if (g_present1_target == nullptr ||
            g_present1_target == g_present_target)
        {
            AppendEvent(
                "\"event\":\"error\","
                "\"stage\":\"hook_present1_unavailable\","
                "\"message\":\"IDXGISwapChain1::Present1 could not be resolved\"");
            MH_RemoveHook(g_resize_buffers_target);
            MH_RemoveHook(g_present_target);
            MH_Uninitialize();
            return false;
        }

        status = MH_CreateHook(
            g_present1_target,
            reinterpret_cast<void *>(&HookPresent1),
            reinterpret_cast<void **>(&g_original_present1));
        if (status != MH_OK)
        {
            AppendEvent(
                "\"event\":\"error\","
                "\"stage\":\"hook_present1\","
                "\"status\":" +
                std::to_string(status));
            MH_RemoveHook(g_resize_buffers_target);
            MH_RemoveHook(g_present_target);
            MH_Uninitialize();
            return false;
        }

        TryCreateEngineFrameHook();
        // LogClientVtable();
        status = MH_EnableHook(MH_ALL_HOOKS);
        if (status != MH_OK)
        {
            AppendEvent(
                "\"event\":\"error\","
                "\"stage\":\"enable_hooks\","
                "\"status\":" +
                std::to_string(status));
            MH_RemoveHook(g_present1_target);
            if (g_frame_stage_notify_target != nullptr)
            {
                MH_RemoveHook(g_frame_stage_notify_target);
            }
            MH_RemoveHook(g_resize_buffers_target);
            MH_RemoveHook(g_present_target);
            MH_Uninitialize();
            return false;
        }

        g_accept_callbacks.store(true, std::memory_order_release);
        g_hooks_installed.store(true, std::memory_order_release);
        AppendEvent(
            "\"event\":\"hooked\","
            "\"d3d_api\":\"D3D11\","
            "\"present1_hooked\":" +
            std::string(g_original_present1 != nullptr ? "true" : "false") + ","
                                                                             "\"engine_frame_hooked\":" +
            std::string(
                g_frame_stage_hook_installed.load(std::memory_order_relaxed)
                    ? "true"
                    : "false") +
            ","
            "\"engine_interface\":\"VClient018\"");
        return true;
    }

    bool DeactivateHooks()
    {
        g_accept_callbacks.store(false, std::memory_order_release);
        if (!g_hooks_installed.load(std::memory_order_acquire))
        {
            return true;
        }

        const MH_STATUS status = MH_DisableHook(MH_ALL_HOOKS);
        if (status != MH_OK && status != MH_ERROR_DISABLED)
        {
            AppendEvent(
                "\"event\":\"error\","
                "\"stage\":\"disable_hooks\","
                "\"status\":" +
                std::to_string(status) + ","
                                         "\"dll_resident\":true");
            return false;
        }

        g_hooks_installed.store(false, std::memory_order_release);
        return true;
    }

    void LogSelection()
    {
        const auto format =
            static_cast<DXGI_FORMAT>(g_format.load(std::memory_order_relaxed));
        const auto feature_level =
            static_cast<D3D_FEATURE_LEVEL>(
                g_feature_level.load(std::memory_order_relaxed));

        std::ostringstream fields;
        fields
            << "\"event\":\"swap_chain_selected\","
            << "\"width\":" << g_width.load(std::memory_order_relaxed) << ','
            << "\"height\":" << g_height.load(std::memory_order_relaxed) << ','
            << "\"format\":" << static_cast<UINT>(format) << ','
            << "\"format_name\":\"" << FormatName(format) << "\","
            << "\"sample_count\":"
            << g_sample_count.load(std::memory_order_relaxed) << ','
            << "\"buffer_count\":"
            << g_buffer_count.load(std::memory_order_relaxed) << ','
            << "\"swap_effect\":"
            << g_swap_effect.load(std::memory_order_relaxed) << ','
            << "\"feature_level\":\"" << FeatureLevelName(feature_level) << "\","
            << "\"device_flags\":"
            << g_device_flags.load(std::memory_order_relaxed) << ','
            << "\"adapter_luid_high\":"
            << g_adapter_luid_high.load(std::memory_order_relaxed) << ','
            << "\"adapter_luid_low\":"
            << g_adapter_luid_low.load(std::memory_order_relaxed) << ','
            << "\"output_window\":"
            << g_selected_window.load(std::memory_order_relaxed);
        AppendEvent(fields.str());
    }

    void LogStats(
        std::uint64_t previous_total,
        std::uint64_t current_total,
        std::uint64_t previous_qpc,
        std::uint64_t current_qpc,
        std::uint64_t qpc_frequency)
    {
        const double seconds = current_qpc > previous_qpc
                                   ? static_cast<double>(current_qpc - previous_qpc) /
                                         static_cast<double>(qpc_frequency)
                                   : 0.0;
        const std::uint64_t interval_presents =
            current_total >= previous_total
                ? current_total - previous_total
                : current_total;
        const double rate = seconds > 0.0
                                ? static_cast<double>(interval_presents) / seconds
                                : 0.0;

        std::ostringstream fields;
        fields << std::fixed << std::setprecision(3)
               << "\"event\":\"stats\","
               << "\"total_presents\":" << current_total << ','
               << "\"present_calls\":"
               << g_present_calls.load(std::memory_order_relaxed) << ','
               << "\"present1_calls\":"
               << g_present1_calls.load(std::memory_order_relaxed) << ','
               << "\"capture_armed\":"
               << (g_capture_armed.load(std::memory_order_relaxed)
                       ? "true"
                       : "false")
               << ','
               << "\"capture_presents\":"
               << (g_capture_armed.load(std::memory_order_relaxed)
                       ? current_total -
                             g_capture_start_total.load(std::memory_order_relaxed)
                       : 0)
               << ','
               << "\"capture_source_samples\":"
               << g_capture_source_samples.load(std::memory_order_relaxed) << ','
               << "\"capture_output_frames\":"
               << g_capture_output_frames.load(std::memory_order_relaxed) << ','
               << "\"capture_clock\":\""
               << (g_capture_engine_sync.load(std::memory_order_relaxed)
                       ? "engine_render_end"
                       : "present")
               << "\","
               << "\"engine_render_ends\":"
               << g_engine_render_ends.load(std::memory_order_relaxed) << ','
               << "\"missed_engine_render_ends\":"
               << g_missed_engine_render_ends.load(std::memory_order_relaxed) << ','
               << "\"interval_presents\":"
               << interval_presents << ','
               << "\"interval_seconds\":" << seconds << ','
               << "\"presents_per_second\":" << rate << ','
               << "\"width\":" << g_width.load(std::memory_order_relaxed) << ','
               << "\"height\":" << g_height.load(std::memory_order_relaxed) << ','
               << "\"resize_count\":"
               << g_resize_count.load(std::memory_order_relaxed) << ','
               << "\"sync_interval\":"
               << g_last_sync_interval.load(std::memory_order_relaxed) << ','
               << "\"present_flags\":"
               << g_last_present_flags.load(std::memory_order_relaxed) << ','
               << "\"last_present_hresult\":"
               << g_last_present_result.load(std::memory_order_relaxed);
        AppendEvent(fields.str());
    }

    DWORD WINAPI ProbeThread(void *)
    {
        if (!InitializeControlPaths())
        {
            FreeLibraryAndExitThread(g_module, 1);
        }
        InitializeDiagnostics();
        SetDiagnosticStage(1);

        const DWORD process_id = GetCurrentProcessId();
        wchar_t mutex_name[128]{};
        swprintf_s(
            mutex_name,
            L"Local\\SourceRenderFlowCaptureProbe_%lu",
            process_id);
        g_singleton_mutex = CreateMutexW(nullptr, FALSE, mutex_name);
        if (g_singleton_mutex == nullptr || GetLastError() == ERROR_ALREADY_EXISTS)
        {
            if (g_singleton_mutex != nullptr)
            {
                CloseHandle(g_singleton_mutex);
            }
            FreeDiagnostics();
            FreeLibraryAndExitThread(g_module, 2);
        }
        SetDiagnosticStage(2);

        AppendEvent(
            "\"event\":\"loaded\","
            "\"pid\":" +
            std::to_string(process_id) + ","
                                         "\"version\":\"" +
            WideToUtf8(kProbeVersion) + "\","
                                        "\"architecture\":\"x64\"");
        SetDiagnosticStage(3);

        if (!IsExpectedOfflineTarget())
        {
            AppendEvent(
                "\"event\":\"refused\","
                "\"reason\":\"The target must be the x64 Momentum Mod Playtest "
                "executable launched with -insecure\"");
            CloseHandle(g_singleton_mutex);
            g_singleton_mutex = nullptr;
            FreeDiagnostics();
            FreeLibraryAndExitThread(g_module, 3);
        }
        SetDiagnosticStage(4);

        SetDiagnosticStage(5);
        if (!InstallHooks())
        {
            CloseHandle(g_singleton_mutex);
            g_singleton_mutex = nullptr;
            FreeDiagnostics();
            // Leave the DLL resident after any hook-installation attempt. If
            // MinHook partially enabled or failed to remove a patch, unloading
            // this code could leave a target pointing into unmapped memory.
            // Restarting the target is the only supported recovery.
            return 4;
        }
        SetDiagnosticStage(6);

        LARGE_INTEGER qpc_frequency_value{};
        LARGE_INTEGER previous_qpc_value{};
        QueryPerformanceFrequency(&qpc_frequency_value);
        QueryPerformanceCounter(&previous_qpc_value);

        std::uint64_t previous_qpc =
            static_cast<std::uint64_t>(previous_qpc_value.QuadPart);
        std::uint64_t previous_total = 0;
        std::uint64_t seen_selection_generation = 0;

        const std::wstring stop_path = ControlFilePath(L"stop");
        const std::wstring snapshot_request_path = ControlFilePath(L"snapshot");
        const std::wstring capture_start_path = ControlFilePath(L"capture_start");
        const std::wstring capture_stop_path = ControlFilePath(L"capture_stop");
        const std::wstring pair_request_path = ControlFilePath(L"pair");

        bool stopping = false;
        while (!stopping)
        {
            if (ConsumeControlFile(stop_path))
            {
                stopping = true;
                break;
            }

            if (ConsumeControlFile(snapshot_request_path))
            {
                g_snapshot_requested.store(true, std::memory_order_release);
                AppendEvent("\"event\":\"snapshot_armed\"");
            }

            if (ConsumeControlFile(capture_start_path))
            {
                AcquireSRWLockExclusive(&g_recorder_lock);
                CloseEncoder();
                ReleaseRecorderResources();
                const bool configured = ReadCaptureConfig();
                const std::uint64_t total =
                    g_total_presents.load(std::memory_order_relaxed);
                const std::uint64_t present =
                    g_present_calls.load(std::memory_order_relaxed);
                const std::uint64_t present1 =
                    g_present1_calls.load(std::memory_order_relaxed);
                const std::uint64_t engine_render_ends =
                    g_engine_render_ends.load(std::memory_order_acquire);
                const bool engine_sync =
                    g_frame_stage_hook_installed.load(std::memory_order_acquire);
                g_capture_start_total.store(total, std::memory_order_relaxed);
                g_capture_start_present.store(present, std::memory_order_relaxed);
                g_capture_start_present1.store(present1, std::memory_order_relaxed);
                g_capture_start_engine_render_ends.store(
                    engine_render_ends, std::memory_order_relaxed);
                g_last_sampled_engine_render_end.store(
                    engine_render_ends, std::memory_order_relaxed);
                g_missed_engine_render_ends.store(0, std::memory_order_relaxed);
                g_capture_engine_sync.store(
                    engine_sync, std::memory_order_release);
                g_capture_source_samples.store(0, std::memory_order_relaxed);
                g_capture_output_frames.store(0, std::memory_order_relaxed);
                g_capture_failed.store(false, std::memory_order_relaxed);
                g_capture_ever_failed.store(false, std::memory_order_relaxed);
                g_capture_finalize_requested.store(
                    false, std::memory_order_relaxed);
                g_capture_armed.store(configured, std::memory_order_release);
                ReleaseSRWLockExclusive(&g_recorder_lock);
                if (configured)
                {
                    AppendEvent(
                        "\"event\":\"capture_started\","
                        "\"mode\":\"gpu_accumulation\","
                        "\"capture_clock\":\"" +
                        std::string(
                            engine_sync ? "engine_render_end" : "present") +
                        "\","
                        "\"engine_frame_hooked\":" +
                        std::string(
                            g_frame_stage_hook_installed.load(
                                std::memory_order_relaxed)
                                ? "true"
                                : "false") +
                        ","
                        "\"source_fps\":" +
                        std::to_string(g_capture_config.source_fps) + "," +
                        "\"output_fps\":" +
                        std::to_string(g_capture_config.output_fps) + "," +
                        "\"exposure\":" +
                        std::to_string(g_capture_config.exposure) + "," +
                        "\"samples_per_frame\":" +
                        std::to_string(g_samples_per_frame) + "," +
                        "\"exposure_samples\":" +
                        std::to_string(g_exposure_samples) + "," +
                        "\"total_presents\":" + std::to_string(total) + "," +
                        "\"present_calls\":" + std::to_string(present) + "," +
                        "\"present1_calls\":" + std::to_string(present1));
                }
                else
                {
                    AppendEvent(
                        "\"event\":\"capture_start_failed\","
                        "\"message\":\"Invalid or missing capture configuration\"");
                }
            }

            if (ConsumeControlFile(capture_stop_path))
            {
                const bool was_armed =
                    g_capture_armed.load(std::memory_order_acquire);
                g_capture_finalize_requested.store(
                    true, std::memory_order_release);
                const ULONGLONG finalize_deadline =
                    GetTickCount64() + 2000;
                while (
                    g_capture_armed.load(std::memory_order_acquire) &&
                    GetTickCount64() < finalize_deadline)
                {
                    Sleep(1);
                }
                g_capture_armed.store(false, std::memory_order_release);
                AcquireSRWLockExclusive(&g_recorder_lock);
                const std::uint64_t total =
                    g_total_presents.load(std::memory_order_relaxed);
                const std::uint64_t present =
                    g_present_calls.load(std::memory_order_relaxed);
                const std::uint64_t present1 =
                    g_present1_calls.load(std::memory_order_relaxed);
                const std::uint64_t engine_render_ends =
                    g_engine_render_ends.load(std::memory_order_relaxed);
                const bool engine_sync =
                    g_capture_engine_sync.load(std::memory_order_relaxed);
                g_capture_finalize_requested.store(
                    false, std::memory_order_relaxed);
                CloseEncoder();
                ReleaseRecorderResources();
                const std::string video_path =
                    JsonEscape(WideToUtf8(g_video_path));
                ReleaseSRWLockExclusive(&g_recorder_lock);
                AppendEvent(
                    "\"event\":\"capture_stopped\","
                    "\"mode\":\"gpu_accumulation\","
                    "\"capture_clock\":\"" +
                    std::string(engine_sync ? "engine_render_end" : "present") + "\","
                                                                                 "\"was_armed\":" +
                    std::string(was_armed ? "true" : "false") + "," +
                    "\"failed\":" +
                    std::string(
                        g_capture_ever_failed.load(std::memory_order_relaxed)
                            ? "true"
                            : "false") +
                    "," +
                    "\"source_samples\":" +
                    std::to_string(
                        g_capture_source_samples.load(std::memory_order_relaxed)) +
                    "," +
                    "\"output_frames\":" +
                    std::to_string(
                        g_capture_output_frames.load(std::memory_order_relaxed)) +
                    "," +
                    "\"video_path\":\"" + video_path + "\"," +
                    "\"captured_presents\":" +
                    std::to_string(
                        total -
                        g_capture_start_total.load(std::memory_order_relaxed)) +
                    "," +
                    "\"captured_present_calls\":" +
                    std::to_string(
                        present -
                        g_capture_start_present.load(std::memory_order_relaxed)) +
                    "," +
                    "\"captured_present1_calls\":" +
                    std::to_string(
                        present1 -
                        g_capture_start_present1.load(std::memory_order_relaxed)) +
                    "," +
                    "\"captured_engine_render_ends\":" +
                    std::to_string(
                        engine_render_ends -
                        g_capture_start_engine_render_ends.load(
                            std::memory_order_relaxed)) +
                    "," +
                    "\"missed_engine_render_ends\":" +
                    std::to_string(
                        g_missed_engine_render_ends.load(
                            std::memory_order_relaxed)));
            }

            if (ConsumeControlFile(pair_request_path))
            {
                g_pair_paths[0][0] = L'\0';
                g_pair_paths[1][0] = L'\0';
                g_pair_result.store(0, std::memory_order_relaxed);
                g_pair_remaining.store(2, std::memory_order_release);
                AppendEvent("\"event\":\"pair_armed\"");
            }

            const LONG pair_result =
                g_pair_result.exchange(0, std::memory_order_acq_rel);
            if (pair_result > 0)
            {
                AppendEvent(
                    "\"event\":\"pair_saved\","
                    "\"first\":\"" +
                    JsonEscape(WideToUtf8(g_pair_paths[0])) + "\","
                                                              "\"second\":\"" +
                    JsonEscape(WideToUtf8(g_pair_paths[1])) + "\"");
            }

            if (g_capture_failed.exchange(false, std::memory_order_acq_rel))
            {
                AppendEvent(
                    "\"event\":\"capture_failed\","
                    "\"message\":\"GPU accumulation or FFmpeg pipe failed\"");
            }
            else if (pair_result < 0)
            {
                AppendEvent(
                    "\"event\":\"pair_failed\","
                    "\"message\":\"Consecutive Present capture failed\"");
            }

            const LONG snapshot_result =
                g_snapshot_result.exchange(0, std::memory_order_acq_rel);
            if (snapshot_result > 0)
            {
                AppendEvent(
                    "\"event\":\"snapshot_saved\","
                    "\"path\":\"" +
                    JsonEscape(WideToUtf8(g_snapshot_path)) + "\"");
            }
            else if (snapshot_result < 0)
            {
                AppendEvent(
                    "\"event\":\"snapshot_failed\","
                    "\"message\":\"The selected backbuffer format or readback "
                    "operation is unsupported\"");
            }

            const std::uint64_t selection_generation =
                g_selection_generation.load(std::memory_order_acquire);
            if (selection_generation != seen_selection_generation)
            {
                seen_selection_generation = selection_generation;
                LogSelection();
            }

            LARGE_INTEGER current_qpc_value{};
            QueryPerformanceCounter(&current_qpc_value);
            const std::uint64_t current_qpc =
                static_cast<std::uint64_t>(current_qpc_value.QuadPart);

            if (current_qpc >= previous_qpc +
                                   static_cast<std::uint64_t>(qpc_frequency_value.QuadPart))
            {
                const std::uint64_t current_total =
                    g_total_presents.load(std::memory_order_relaxed);
                LogStats(
                    previous_total,
                    current_total,
                    previous_qpc,
                    current_qpc,
                    static_cast<std::uint64_t>(qpc_frequency_value.QuadPart));
                previous_total = current_total;
                previous_qpc = current_qpc;
            }

            Sleep(100);
        }

        AppendEvent("\"event\":\"stopping\"");
        AcquireSRWLockExclusive(&g_recorder_lock);
        g_capture_armed.store(false, std::memory_order_release);
        CloseEncoder();
        ReleaseRecorderResources();
        ReleaseSRWLockExclusive(&g_recorder_lock);
        const bool hooks_disabled = DeactivateHooks();
        AppendEvent(
            "\"event\":\"stopped\","
            "\"hooks_disabled\":" +
            std::string(hooks_disabled ? "true" : "false") + ","
                                                             "\"dll_resident\":true,"
                                                             "\"total_presents\":" +
            std::to_string(
                g_total_presents.load(std::memory_order_relaxed)));

        if (g_singleton_mutex != nullptr)
        {
            CloseHandle(g_singleton_mutex);
            g_singleton_mutex = nullptr;
        }

        FreeDiagnostics();
        return 0;
    }

} // namespace

extern "C" __declspec(dllexport) unsigned int
SourceRenderFlowCaptureProbeVersion()
{
    return 1;
}

BOOL WINAPI DllMain(HINSTANCE instance, DWORD reason, void *)
{
    if (reason == DLL_PROCESS_ATTACH)
    {
        g_module = instance;
        DisableThreadLibraryCalls(instance);

        HANDLE thread = CreateThread(
            nullptr, 0, ProbeThread, nullptr, 0, nullptr);
        if (thread == nullptr)
        {
            return FALSE;
        }
        CloseHandle(thread);
    }
    return TRUE;
}