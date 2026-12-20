"""Jupyter kernels for notes and notebooks.

One kernel per file and kernel name, so state carries between blocks the way it does in a notebook.
A run starts in the background. The plugin polls it, and each poll waits up to a second for new output.
Outputs use the nbformat shape, so notebooks can store them as they are. Run and Session come
from cyberpunk_shared, which Construct Lab uses too.
"""
import threading
import time
from collections import OrderedDict

from cyberpunk_shared.kernels import MAX_RUNS, KernelError, Run, Session
from jupyter_client.kernelspec import KernelSpecManager, NoSuchKernel
from jupyter_client.manager import KernelManager

from .env import KERNEL, EnvError, VaultPython

class KernelPool:
    def __init__(self, env: VaultPython, idle_minutes: float = 60):
        self.env = env
        self.specs = KernelSpecManager()
        self.specs.kernel_dirs = [str(env.kernel_dir), *self.specs.kernel_dirs]
        self.idle_s = idle_minutes * 60
        self.sessions: dict[tuple[str, str], Session] = {}
        self.runs: OrderedDict[str, Run] = OrderedDict()
        self._lock = threading.Lock()
        self._starting: dict[tuple[str, str], threading.Lock] = {}
        self._stop = threading.Event()
        threading.Thread(target=self._cull, daemon=True, name='kernel cull').start()

    def kernels(self) -> list[dict]:
        """Kernels to pick from. The vault's Python stands in for `python3`."""
        out = [{'name': KERNEL, 'language': 'python', 'display_name': 'Python (vault)'}]
        for name, info in sorted(self.specs.get_all_specs().items()):
            if name in (KERNEL, 'python3'):
                continue
            spec = info['spec']
            out.append({'name': name, 'language': spec.get('language', ''),
                        'display_name': spec.get('display_name', name)})
        return out

    def resolve(self, kernel: str = '', language: str = '') -> str:
        """A kernel name from a name, a language, or both. Python means the vault's Python."""
        if kernel in ('', 'python3', 'python', KERNEL) and (kernel or language.lower() in ('python', 'py', 'python3')):
            return KERNEL
        names = {k['name']: k for k in self.kernels()}
        if kernel in names:
            return kernel
        lang = language.lower()
        for k in names.values():
            if lang and k['language'].lower() == lang:
                return k['name']
        raise KernelError(f'No Jupyter kernel for {kernel or language}. Install one, then restart the sidecar.')

    def run(self, path: str, code: str, kernel: str = '', language: str = '') -> Run:
        name = self.resolve(kernel, language)
        run = Run(path=path, kernel=name)
        with self._lock:
            self.runs[run.id] = run
            while len(self.runs) > MAX_RUNS:
                self.runs.popitem(last=False)
        threading.Thread(target=self._start, args=(run, code), daemon=True, name=f'run {run.id}').start()
        return run

    def get(self, run_id: str) -> Run | None:
        return self.runs.get(run_id)

    def interrupt(self, path: str, kernel: str = '') -> int:
        found = self._find(path, kernel)
        for s in found:
            s.km.interrupt_kernel()
        return len(found)

    def restart(self, path: str, kernel: str = '') -> int:
        found = self._find(path, kernel)
        for s in found:
            s.restart()
        return len(found)

    def shutdown(self, path: str | None = None, kernel: str = '') -> int:
        name = self.resolve(kernel) if kernel else ''
        with self._lock:
            found = [s for key, s in self.sessions.items()
                     if path is None or (key[0] == path and name in ('', key[1]))]
            for s in found:
                self.sessions.pop((s.path, s.kernel), None)
        for s in found:
            s.shutdown()
        return len(found)

    def close(self) -> None:
        self._stop.set()
        self.shutdown()

    def status(self) -> list[dict]:
        return [{'path': s.path, 'kernel': s.kernel, 'busy': s.busy} for s in list(self.sessions.values())]

    def _find(self, path: str, kernel: str) -> list[Session]:
        name = self.resolve(kernel) if kernel else ''
        return [s for (p, k), s in list(self.sessions.items()) if p == path and name in ('', k)]

    def _start(self, run: Run, code: str) -> None:
        try:
            session = self._session(run)
            session.execute(run, code)
        except (EnvError, KernelError, NoSuchKernel) as e:
            run.finish('error', str(e))
        except Exception as e:  # noqa: BLE001  the plugin shows the message
            run.finish('error', f'Could not run the code: {e}')

    def _session(self, run: Run) -> Session:
        key = (run.path, run.kernel)
        with self._lock:
            if (s := self.sessions.get(key)) and not s.closed:
                return s
            gate = self._starting.setdefault(key, threading.Lock())
        with gate:  # a second run for the same file waits for the first kernel instead of starting another
            with self._lock:
                if (s := self.sessions.get(key)) and not s.closed:
                    return s
            if run.kernel == KERNEL:
                self.env.ensure(lambda step: run.update(state='starting', step=step))
            run.update(state='starting', step='starting the kernel')
            km = KernelManager(kernel_name=run.kernel, kernel_spec_manager=self.specs)
            km.start_kernel(cwd=self._cwd(run.path))
            try:
                s = Session(run.path, run.kernel, km, self._forget)
            except Exception:
                km.shutdown_kernel(now=True)
                raise
            with self._lock:
                self.sessions[key] = s
            return s

    def _cwd(self, path: str) -> str:
        """Run code from the file's folder, so relative paths in it work."""
        vault = self.env.venv.parent.parent
        folder = (vault / path).parent
        return str(folder if folder.is_dir() and folder.resolve().is_relative_to(vault.resolve()) else vault)

    def _forget(self, session: Session) -> None:
        with self._lock:
            if self.sessions.get((session.path, session.kernel)) is session:
                del self.sessions[(session.path, session.kernel)]

    def _cull(self) -> None:
        while not self._stop.wait(60):
            now = time.monotonic()
            with self._lock:
                idle = [s for s in self.sessions.values() if not s.busy and now - s.last_used > self.idle_s]
                for s in idle:
                    del self.sessions[(s.path, s.kernel)]
            for s in idle:
                s.shutdown()
