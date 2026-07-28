#define WIN32_LEAN_AND_MEAN
#define NOMINMAX

#include <windows.h>
#include <d3d11.h>
#include <dxgi.h>

#include <cstdio>
#include <cwchar>

#pragma comment(lib, "d3d11.lib")
#pragma comment(lib, "dxgi.lib")
#pragma comment(lib, "user32.lib")

namespace
{

LRESULT CALLBACK TestWindowProc(
    HWND window,
    UINT message,
    WPARAM wparam,
    LPARAM lparam)
{
    if (message == WM_CLOSE)
    {
        DestroyWindow(window);
        return 0;
    }
    if (message == WM_DESTROY)
    {
        PostQuitMessage(0);
        return 0;
    }
    return DefWindowProcW(window, message, wparam, lparam);
}

unsigned int ReadUnsignedArgument(
    int argument_count,
    wchar_t** arguments,
    const wchar_t* name,
    unsigned int fallback)
{
    for (int index = 1; index + 1 < argument_count; ++index)
    {
        if (_wcsicmp(arguments[index], name) == 0)
        {
            wchar_t* end = nullptr;
            const unsigned long value = wcstoul(
                arguments[index + 1], &end, 10);
            if (end != arguments[index + 1] && *end == L'\0')
            {
                return static_cast<unsigned int>(value);
            }
        }
    }
    return fallback;
}

HRESULT CreateRenderTarget(
    IDXGISwapChain* swap_chain,
    ID3D11Device* device,
    ID3D11RenderTargetView** output_render_target)
{
    *output_render_target = nullptr;

    ID3D11Texture2D* back_buffer = nullptr;
    HRESULT result = swap_chain->GetBuffer(
        0,
        __uuidof(ID3D11Texture2D),
        reinterpret_cast<void**>(&back_buffer));
    if (SUCCEEDED(result))
    {
        result = device->CreateRenderTargetView(
            back_buffer, nullptr, output_render_target);
        back_buffer->Release();
    }
    return result;
}

HRESULT ResizeRenderTarget(
    IDXGISwapChain* swap_chain,
    ID3D11Device* device,
    ID3D11DeviceContext* context,
    ID3D11RenderTargetView** render_target,
    UINT width,
    UINT height)
{
    context->OMSetRenderTargets(0, nullptr, nullptr);
    if (*render_target != nullptr)
    {
        (*render_target)->Release();
        *render_target = nullptr;
    }

    HRESULT result = swap_chain->ResizeBuffers(
        0, width, height, DXGI_FORMAT_UNKNOWN, 0);
    if (SUCCEEDED(result))
    {
        result = CreateRenderTarget(
            swap_chain, device, render_target);
    }
    return result;
}

} // namespace

int wmain(int argument_count, wchar_t** arguments)
{
    const unsigned int frames = ReadUnsignedArgument(
        argument_count, arguments, L"--frames", 5000);
    const unsigned int sleep_ms = ReadUnsignedArgument(
        argument_count, arguments, L"--sleep-ms", 1);
    const unsigned int startup_delay_ms = ReadUnsignedArgument(
        argument_count, arguments, L"--startup-delay-ms", 1500);
    const unsigned int resize_frame = ReadUnsignedArgument(
        argument_count, arguments, L"--resize-frame", frames / 2);

    const HINSTANCE instance = GetModuleHandleW(nullptr);
    constexpr wchar_t class_name[] =
        L"SourceRenderFlowCaptureProbeTestHost";

    WNDCLASSEXW window_class{};
    window_class.cbSize = sizeof(window_class);
    window_class.lpfnWndProc = TestWindowProc;
    window_class.hInstance = instance;
    window_class.lpszClassName = class_name;
    window_class.hCursor = LoadCursorW(nullptr, IDC_ARROW);

    if (RegisterClassExW(&window_class) == 0)
    {
        std::fwprintf(
            stderr,
            L"RegisterClassExW failed: %lu\n",
            GetLastError());
        return 1;
    }

    HWND window = CreateWindowExW(
        0,
        class_name,
        L"SourceRenderFlow D3D11 capture probe test host",
        WS_OVERLAPPEDWINDOW,
        CW_USEDEFAULT,
        CW_USEDEFAULT,
        640,
        360,
        nullptr,
        nullptr,
        instance,
        nullptr);
    if (window == nullptr)
    {
        std::fwprintf(
            stderr,
            L"CreateWindowExW failed: %lu\n",
            GetLastError());
        UnregisterClassW(class_name, instance);
        return 1;
    }

    DXGI_SWAP_CHAIN_DESC swap_description{};
    swap_description.BufferDesc.Width = 640;
    swap_description.BufferDesc.Height = 360;
    swap_description.BufferDesc.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
    swap_description.SampleDesc.Count = 1;
    swap_description.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT;
    swap_description.BufferCount = 2;
    swap_description.OutputWindow = window;
    swap_description.Windowed = TRUE;
    swap_description.SwapEffect = DXGI_SWAP_EFFECT_DISCARD;

    const D3D_FEATURE_LEVEL requested_levels[] = {
        D3D_FEATURE_LEVEL_11_1,
        D3D_FEATURE_LEVEL_11_0,
        D3D_FEATURE_LEVEL_10_1,
        D3D_FEATURE_LEVEL_10_0,
    };

    IDXGISwapChain* swap_chain = nullptr;
    ID3D11Device* device = nullptr;
    ID3D11DeviceContext* context = nullptr;
    D3D_FEATURE_LEVEL created_level{};

    HRESULT result = D3D11CreateDeviceAndSwapChain(
        nullptr,
        D3D_DRIVER_TYPE_HARDWARE,
        nullptr,
        D3D11_CREATE_DEVICE_BGRA_SUPPORT,
        requested_levels,
        ARRAYSIZE(requested_levels),
        D3D11_SDK_VERSION,
        &swap_description,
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
            D3D11_CREATE_DEVICE_BGRA_SUPPORT,
            requested_levels + 1,
            ARRAYSIZE(requested_levels) - 1,
            D3D11_SDK_VERSION,
            &swap_description,
            &swap_chain,
            &device,
            &created_level,
            &context);
    }

    if (FAILED(result))
    {
        std::fwprintf(
            stderr,
            L"D3D11CreateDeviceAndSwapChain failed: 0x%08lx\n",
            static_cast<unsigned long>(result));
        DestroyWindow(window);
        UnregisterClassW(class_name, instance);
        return 1;
    }

    ID3D11RenderTargetView* render_target = nullptr;
    result = CreateRenderTarget(
        swap_chain, device, &render_target);
    if (FAILED(result))
    {
        std::fwprintf(
            stderr,
            L"Creating the test render target failed: 0x%08lx\n",
            static_cast<unsigned long>(result));
        context->Release();
        device->Release();
        swap_chain->Release();
        DestroyWindow(window);
        UnregisterClassW(class_name, instance);
        return 1;
    }

    std::wprintf(
        L"SourceRenderFlow D3D11 test host ready. PID=%lu, "
        L"frames=%u, startup_delay_ms=%u\n",
        GetCurrentProcessId(),
        frames,
        startup_delay_ms);
    std::fflush(stdout);

    Sleep(startup_delay_ms);

    bool running = true;
    unsigned int rendered = 0;
    for (; running && rendered < frames; ++rendered)
    {
        MSG message{};
        while (PeekMessageW(&message, nullptr, 0, 0, PM_REMOVE))
        {
            if (message.message == WM_QUIT)
            {
                running = false;
                break;
            }
            TranslateMessage(&message);
            DispatchMessageW(&message);
        }

        if (resize_frame < frames && rendered == resize_frame)
        {
            constexpr UINT resized_width = 800;
            constexpr UINT resized_height = 450;
            result = ResizeRenderTarget(
                swap_chain,
                device,
                context,
                &render_target,
                resized_width,
                resized_height);
            if (FAILED(result))
            {
                std::fwprintf(
                    stderr,
                    L"ResizeBuffers failed at frame %u: 0x%08lx\n",
                    rendered,
                    static_cast<unsigned long>(result));
                running = false;
                break;
            }

            std::wprintf(
                L"Resized the test backbuffer at frame %u to %ux%u.\n",
                rendered,
                resized_width,
                resized_height);
            std::fflush(stdout);
        }

        const float phase =
            static_cast<float>(rendered % 600) / 599.0f;
        const float color[4] = {
            phase,
            1.0f - phase,
            0.25f + phase * 0.5f,
            1.0f,
        };

        context->ClearRenderTargetView(render_target, color);
        result = swap_chain->Present(0, 0);
        if (FAILED(result))
        {
            std::fwprintf(
                stderr,
                L"Present failed at frame %u: 0x%08lx\n",
                rendered,
                static_cast<unsigned long>(result));
            running = false;
            break;
        }

        if (sleep_ms != 0)
        {
            Sleep(sleep_ms);
        }
    }

    std::wprintf(L"Test host finished after %u Presents.\n", rendered);

    if (render_target != nullptr)
    {
        render_target->Release();
    }
    context->Release();
    device->Release();
    swap_chain->Release();
    DestroyWindow(window);
    UnregisterClassW(class_name, instance);
    return rendered == frames ? 0 : 1;
}
