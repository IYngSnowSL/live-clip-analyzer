"""Classify inventory metadata and inspect ZIP indexes; never execute models."""
import collections
import csv
import hashlib
import json
from pathlib import Path
import zipfile

BASE = Path(__file__).resolve().parent

def classify(row):
    path = row['path'].lower().replace('\\', '/')
    name = Path(row['path']).name.lower()
    ext = row['extension']
    if row['reason'] == 'uninspected_archive_candidate':
        return 'archive_index_only'
    if '/models/text_encoders/' in path:
        return 'comfyui_text_encoder_not_chat_deployment'
    if 'g:/ai/comfyui/models/' in path:
        return 'image_generation_component'
    if 'faster-whisper-large-v2/model.bin' in path or name == 'ggml-small.bin':
        return 'speech_recognition_weight'
    if any(value in path for value in ['/faster_whisper/assets/', '/tools/models/ggml-silero']):
        return 'speech_pipeline_auxiliary'
    if '/ultimate vocal remover/models/' in path:
        return 'audio_separation_or_denoise'
    if '/.rembg/' in path or '/.u2net/' in path:
        return 'background_removal'
    if '/dvamltestassets/' in path or '/onnxruntime/datasets/' in path or (
            '/site-packages/' in path and '/tests/' in path):
        return 'developer_test_asset_not_production_model'
    if ext == '.pth' and row['bytes'] < 100000 or '/vim' in path or '/tutor/' in path:
        return 'non_model_filename_collision'
    if ext in {'.onnx', '.ort', '.tflite', '.safetensors', '.gguf', '.ggml', '.caffemodel', '.weights'}:
        return 'application_bundled_model_candidate'
    if ext in {'.model', '.mnn', '.liteavbin', '.liteavparams'}:
        return 'proprietary_format_or_tokenizer_candidate'
    if any(value in path for value in ['/sensei_models/', '/required/upscale/', '/ncnnmodel/',
               '/resources/raw/', '/models/models.bin', '/sogouinput/']) or any(
               value in name for value in ['nsmodel', 'cldnnweights', 'vivid_model', 'client_model']):
        return 'proprietary_or_specialized_model_candidate'
    if ext in {'.pt', '.pth', '.ckpt', '.h5', '.hdf5', '.pdparams', '.rknn'}:
        return 'unconfirmed_weight_candidate'
    return 'other_binary_or_metadata_not_confirmed_model'


def main():
    scan = json.loads((BASE / 'local-model-scan.json').read_text(encoding='utf-8'))
    rows = [dict(row, classification=classify(row)) for result in scan['results'] for row in result['candidates']]
    (BASE / 'local-model-classified.json').write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding='utf-8')
    with (BASE / 'local-model-classified.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    archives = []
    for row in rows:
        if row['classification'] != 'archive_index_only':
            continue
        try:
            with zipfile.ZipFile(row['path']) as archive:
                entries = [{'name': item.filename, 'bytes': item.file_size} for item in archive.infolist()]
            archives.append({'path': row['path'], 'entries': entries})
        except Exception as exc:
            archives.append({'path': row['path'], 'error_type': type(exc).__name__})
    (BASE / 'archive-indexes.json').write_text(json.dumps(archives, ensure_ascii=False, indent=2), encoding='utf-8')
    duplicates = []
    for row in rows:
        if Path(row['path']).name in {'ggml-small.bin', 'ggml-silero-v6.2.0.bin'}:
            if not Path(row['path']).is_file():
                duplicates.append({'path': row['path'], 'status': 'missing_at_hash_check'})
                continue
            digest = hashlib.sha256()
            with open(row['path'], 'rb') as stream:
                for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b''):
                    digest.update(chunk)
            duplicates.append({'path': row['path'], 'bytes': row['bytes'], 'sha256': digest.hexdigest()})
    (BASE / 'duplicate-weight-hashes.json').write_text(json.dumps(duplicates, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'classifications': dict(collections.Counter(row['classification'] for row in rows)),
        'archive_model_entries': [{'path': row['path'], 'entries': row.get('entries', [])[:8]}
                 for row in archives if 'full-line' in row['path'] or 'liteav' in row['path']]}, ensure_ascii=True))

if __name__ == '__main__':
    main()
