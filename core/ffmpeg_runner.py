import subprocess
import threading
import shlex # Pentru parsarea corectă a comenzilor


def _normalize_returncode(returncode: int) -> int:
    """Convert Windows DWORD exit codes to signed values usable by Qt signals."""
    if returncode > 0x7FFFFFFF:
        returncode -= 0x100000000
    return returncode


class FFmpegRunner:
    def __init__(self, on_output, on_finished):
        self.on_output   = on_output
        self.on_finished = on_finished
        self._proc       = None

    def run(self, cmd: str):
        def worker():
            try:
                # OPTIMIZARE 1: Folosim shlex pentru a converti string-ul în listă
                # Asta ne permite să rulăm shell=False, care este mult mai sigur și ușor de ucis
                if isinstance(cmd, str):
                    args = shlex.split(cmd)
                else:
                    args = cmd

                self._proc = subprocess.Popen(
                    args, 
                    stdout=subprocess.PIPE, 
                    stderr=subprocess.STDOUT,
                    universal_newlines=True, # Automat decodează UTF-8
                    bufsize=1 # Line buffered
                )

                for line in self._proc.stdout:
                    if line:
                        self.on_output(line)
                
                self._proc.wait()
                self.on_finished(_normalize_returncode(self._proc.returncode))
            except Exception as e:
                self.on_output(f"Error starting process: {e}")
                self.on_finished(-1)

        threading.Thread(target=worker, daemon=True).start()

    def kill(self):
        """Omoară procesul și toți copiii acestuia."""
        if self._proc:
            try:
                # Pe Windows, uneori .kill() nu e suficient pentru procese pornite prin shell
                # Dar cu shell=False (optimizarea de mai sus), .terminate() e suficient de elegant
                self._proc.terminate()
                # Așteptăm puțin să se închidă
                threading.Timer(2.0, self._force_kill).start()
            except Exception:
                pass

    def _force_kill(self):
        if self._proc and self._proc.poll() is None:
            try: self._proc.kill()
            except: pass