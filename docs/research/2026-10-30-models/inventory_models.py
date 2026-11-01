"""Read-only local model inventory. Never loads weights or reads credentials.

Run with Python on Windows; the sole positional argument is the output directory.
Scans fixed/removable drives, does not traverse directory reparse points, and
records inaccessible locations. Filename candidates are not proof of usability.
"""
import concurrent.futures
import csv
import ctypes
import datetime
import json
import os
from pathlib import Path
import shutil
import string
import sys
import time

EXTENSIONS = {'.gguf', '.ggml', '.safetensors', '.onnx', '.onnx_data', '.pt',
              '.pth', '.ckpt', '.tflite', '.caffemodel', '.h5', '.hdf5',
              '.pb', '.pdparams', '.pdiparams', '.rknn', '.engine', '.weights',
              '.mlmodel', '.mlmodelc', '.ort', '.ncnn', '.param', '.params',
              '.jit', '.torchscript', '.pdmodel', '.t7', '.model', '.mnn',
              '.liteavbin', '.liteavparams', '.dlc', '.nnef'}
RUNTIME_NAMES = {'ollama.exe', 'llama-server.exe', 'llama-cli.exe',
                 'lm studio.exe', 'lms.exe', 'gpt4all.exe', 'jan.exe',
                 'faster-whisper-xxl.exe', 'whisper-cli.exe', 'whisper-server.exe'}


def scan(root):
    started = time.time()
    result = {'root': root, 'files_seen': 0, 'directories_seen': 0,
              'errors': [], 'reparse_directories': [], 'candidates': [],
              'runtimes': [], 'model_markers': []}
    def error(exc):
        result['errors'].append({'path': str(exc.filename), 'errno': exc.errno,
                                 'winerror': getattr(exc, 'winerror', None)})
    for directory, dirs, files in os.walk(root, topdown=True, onerror=error, followlinks=False):
        result['directories_seen'] += 1
        retained = []
        for name in dirs:
            path = os.path.join(directory, name)
            try:
                stat = os.lstat(path)
                if getattr(stat, 'st_file_attributes', 0) & 0x400:
                    result['reparse_directories'].append(path)
                else:
                    retained.append(name)
            except OSError as exc:
                error(exc)
        dirs[:] = retained
        lowerdir = directory.lower().replace('\\', '/')
        for name in files:
            result['files_seen'] += 1
            lower = name.lower()
            path = os.path.join(directory, name)
            if lower in RUNTIME_NAMES:
                result['runtimes'].append(path)
            if lower in {'model.safetensors.index.json', 'pytorch_model.bin.index.json',
                         'modules.json', 'tokenizer_config.json', 'adapter_config.json'}:
                result['model_markers'].append(path)
            suffix = Path(lower).suffix
            reason = None
            if suffix in EXTENSIONS:
                reason = 'weight_or_model_extension_candidate'
            elif suffix == '.bin':
                reason = 'generic_bin_candidate'
            elif suffix in {'.pkl', '.pickle', '.joblib', '.dat'} and any(
                    word in lower for word in ('model', 'weight', 'neural')):
                reason = 'named_model_candidate_uninspected'
            elif '/blobs' in lowerdir and ('huggingface' in lowerdir or
                    'models--' in lowerdir or 'ollama' in lowerdir or lower.startswith('sha256')):
                reason = 'model_cache_blob_candidate'
            elif suffix in {'.zip', '.7z', '.rar', '.tar', '.gz'} and any(
                    word in lower for word in ('whisper', 'qwen', 'llama', 'sensevoice', 'model', '模型')):
                reason = 'uninspected_archive_candidate'
            if not reason:
                continue
            try:
                stat = os.stat(path)
                if suffix == '.bin' and stat.st_size < 1024 * 1024 and not any(
                        word in lower for word in ('model', 'pytorch', 'ggml', 'weight')):
                    continue
                if reason == 'model_cache_blob_candidate' and stat.st_size < 1024 * 1024:
                    continue
                result['candidates'].append({'path': path, 'bytes': stat.st_size,
                    'extension': suffix, 'reason': reason,
                    'is_file_symlink': os.path.islink(path)})
            except OSError as exc:
                error(exc)
    result['elapsed_seconds'] = round(time.time() - started, 2)
    print(json.dumps({'finished': root, 'files': result['files_seen'],
                      'candidates': len(result['candidates']), 'errors': len(result['errors'])}), flush=True)
    return result


def main():
    output = Path(sys.argv[1]).resolve()
    output.mkdir(parents=True, exist_ok=True)
    drives = []
    for letter in string.ascii_uppercase:
        root = letter + ':\\'
        kind = ctypes.windll.kernel32.GetDriveTypeW(root)
        if kind not in (0, 1):
            record = {'root': root, 'drive_type': kind, 'scanned': kind in (2, 3)}
            try:
                usage = shutil.disk_usage(root)
                record.update(total_bytes=usage.total, free_bytes=usage.free)
            except OSError:
                record['usage_unavailable'] = True
            drives.append(record)
    report = {'captured_at': datetime.datetime.now().astimezone().isoformat(),
        'method': 'recursive filename/stat scan; fixed and removable drives; no inference; no archive expansion',
        'drive_types': {'2': 'removable', '3': 'fixed', '4': 'network', '5': 'optical', '6': 'ramdisk'},
        'drives': drives, 'results': []}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        for result in pool.map(scan, [d['root'] for d in drives if d['scanned']]):
            report['results'].append(result)
    (output / 'local-model-scan.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    rows = [row for result in report['results'] for row in result['candidates']]
    with (output / 'local-model-files.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=['path', 'bytes', 'extension', 'reason', 'is_file_symlink'])
        writer.writeheader()
        writer.writerows(sorted(rows, key=lambda row: row['path'].lower()))
    print(json.dumps({'total_candidates': len(rows), 'output': str(output)}), flush=True)


if __name__ == '__main__':
    main()
