"""Public GitHub metadata only; no auth tokens, downloads, or repository edits."""
import concurrent.futures
import csv
import datetime
import json
from pathlib import Path
import urllib.parse
import urllib.request

REPOS = ['QwenLM/Qwen3.5', 'QwenLM/Qwen3', 'QwenLM/Qwen3-ASR',
 'FunAudioLLM/SenseVoice', 'modelscope/FunASR', 'SYSTRAN/faster-whisper',
 'openai/whisper', 'ggml-org/llama.cpp', 'ollama/ollama',
 'Purfview/whisper-standalone-win', 'm-bain/whisperX', 'snakers4/silero-vad',
 'pyannote/pyannote-audio', 'PaddlePaddle/PaddleOCR', 'QwenLM/Qwen3-VL',
 'FireRedTeam/FireRedASR', 'ggml-org/whisper.cpp', 'Huanshere/VideoLingo',
 'WEIFENG2333/VideoCaptioner', 'zhouxiaoka/autoclip',
 'FireRedTeam/FireRedASR2S', 'FlagOpen/FlagEmbedding', 'QwenLM/Qwen3-Embedding']
QUERIES = ['Qwen local inference', 'topic:speech-recognition language:Python',
           'OpenAI compatible local inference', '自动剪辑', '直播 切片']

def get(path):
    request = urllib.request.Request('https://api.github.com/' + path,
                headers={'User-Agent': 'local-model-research', 'Accept': 'application/vnd.github+json'})
    with urllib.request.urlopen(request, timeout=25) as response:
        return json.load(response)

def repo(name):
    try:
        data = get('repos/' + name)
        return dict(requested_repo=name, **{k: data.get(k) for k in
          ['full_name', 'html_url', 'description', 'stargazers_count', 'forks_count',
           'open_issues_count', 'language', 'license', 'pushed_at', 'archived',
           'default_branch', 'topics']})
    except Exception as exc:
        return {'requested_repo': name, 'error_type': type(exc).__name__,
                'http_status': getattr(exc, 'code', None)}

def main():
    out = Path(__file__).resolve().parent
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(repo, REPOS))
    searches = []
    for query in QUERIES:
        try:
            data = get('search/repositories?' + urllib.parse.urlencode(
                {'q': query, 'per_page': 6, 'sort': 'stars'}))
            searches.append({'query': query, 'total_count': data['total_count'],
                             'items': [{k: item.get(k) for k in
                              ['full_name', 'html_url', 'description']} for item in data['items']]})
        except Exception as exc:
            searches.append({'query': query, 'error_type': type(exc).__name__,
                              'http_status': getattr(exc, 'code', None)})
    report = {'captured_at': datetime.datetime.now().astimezone().isoformat(),
              'auth': 'anonymous public API; no credentials', 'repos': rows, 'searches': searches}
    (out / 'github-metadata.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    fields = ['requested_repo', 'full_name', 'html_url', 'stargazers_count', 'forks_count',
              'open_issues_count', 'language', 'license_spdx', 'pushed_at', 'archived', 'http_status']
    with (out / 'github-metadata.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            output = {key: row.get(key) for key in fields}
            output['license_spdx'] = (row.get('license') or {}).get('spdx_id')
            writer.writerow(output)
    print(json.dumps({'repos': len(rows), 'searches': len(searches),
                      'saved': str(out / 'github-metadata.json')}, ensure_ascii=True))

if __name__ == '__main__':
    main()
