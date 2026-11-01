"""Read selected non-secret settings and machine metadata. No model loading."""
import ctypes
import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import winreg

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from app.config import load_config

def main():
    cfg = load_config()
    memory_fields = [('dwLength', ctypes.c_ulong), ('dwMemoryLoad', ctypes.c_ulong)]
    memory_fields += [(name, ctypes.c_ulonglong) for name in
         ['ullTotalPhys', 'ullAvailPhys', 'ullTotalPageFile', 'ullAvailPageFile',
          'ullTotalVirtual', 'ullAvailVirtual', 'ullAvailExtendedVirtual']]
    class MemoryStatus(ctypes.Structure):
        _fields_ = memory_fields
    status = MemoryStatus()
    status.dwLength = ctypes.sizeof(status)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
            r'HARDWARE\DESCRIPTION\System\CentralProcessor\0') as key:
        cpu = winreg.QueryValueEx(key, 'ProcessorNameString')[0]
    safe_env_names = ['OLLAMA_MODELS', 'HF_HOME', 'HF_HUB_CACHE', 'HUGGINGFACE_HUB_CACHE',
                      'TRANSFORMERS_CACHE', 'TORCH_HOME', 'MODELSCOPE_CACHE',
                      'LMSTUDIO_HOME', 'GPT4ALL_MODEL_PATH', 'JAN_DATA_FOLDER']
    report = {'captured_at': datetime.datetime.now().astimezone().isoformat(),
      'cpu': cpu, 'logical_cpus': os.cpu_count(),
      'memory_total_bytes': status.ullTotalPhys, 'memory_available_bytes': status.ullAvailPhys,
      'model_path_environment': {name: os.environ.get(name) for name in safe_env_names},
      'runtimes_on_path': {name: shutil.which(name) for name in
          ['ollama', 'llama-server', 'llama-cli', 'lms', 'faster-whisper-xxl', 'ffmpeg']},
      'project': {'llm_model': cfg.ai.llm_model, 'asr_remote_model': cfg.ai.asr_model,
          'vision_reserved_model': cfg.ai.vision_model,
          'asr': {key: cfg.asr.get(key) for key in ['engine', 'local_model_path',
              'local_whisper_bin', 'local_device', 'local_compute_type',
              'local_batched', 'local_fallback_cpu']},
          'llm_base_url_is_explicit': bool(cfg.ai.endpoints.llm.base_url)},
      'source_hashes': {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
          for path in ROOT.joinpath('app').rglob('*') if path.is_file() and
          path.suffix in {'.py', '.js', '.html', '.css'}},
      'config_hashes': {name: hashlib.sha256(ROOT.joinpath(name).read_bytes()).hexdigest()
                       for name in ['config.yaml', 'config.local.yaml']}}
    try:
        report['gpu_csv'] = subprocess.check_output(['nvidia-smi',
           '--query-gpu=name,memory.total,memory.used,memory.free,driver_version',
           '--format=csv,noheader'], text=True, timeout=10).strip()
    except Exception as exc:
        report['gpu_error_type'] = type(exc).__name__
    out = Path(__file__).resolve().parent / 'runtime-snapshot.json'
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({key: value for key, value in report.items()
                      if key not in {'source_hashes', 'config_hashes'}}, ensure_ascii=True))

if __name__ == '__main__':
    main()
