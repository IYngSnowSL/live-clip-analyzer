"""Public video metadata only. No cookies, login, video download or inference."""
import datetime
import json
from pathlib import Path
import urllib.request

VIDEOS = ['BV1FLPhzEERF', 'BV1kB6bBnEV1', 'BV1mDGCznEP1',
          'BV1LZxDe4Eje', 'BV1Mi421a7Wm', 'BV1XBqyYLE7y',
          'BV1DrVwzgEAo', 'BV1vkw4zxEtP', 'BV1jHqzBwEz5', 'BV141GtzzEuG']

def main():
    rows = []
    for bvid in VIDEOS:
        url = 'https://api.bilibili.com/x/web-interface/view?bvid=' + bvid
        row = {'bvid': bvid, 'video_url': 'https://www.bilibili.com/video/' + bvid + '/',
               'metadata_url': url}
        try:
            request = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(request, timeout=15) as response:
                payload = json.load(response)
            row['api_code'] = payload.get('code')
            if payload.get('code') == 0 and isinstance(payload.get('data'), dict):
                data = payload['data']
                row.update({key: data.get(key) for key in ['title', 'pubdate', 'duration']})
                row['author'] = data.get('owner', {}).get('name')
                row['description_excerpt'] = data.get('desc', '')[:500]
                row['verification'] = 'public_api_metadata_only_not_watched'
            else:
                row['verification'] = 'search_index_only_api_unavailable'
        except Exception as exc:
            row.update(error_type=type(exc).__name__, http_status=getattr(exc, 'code', None),
                       verification='search_index_only_api_unavailable')
        rows.append(row)
        print(json.dumps({k: row.get(k) for k in ['bvid','api_code','http_status','verification']}, ensure_ascii=True), flush=True)
    out = Path(__file__).resolve().parent / 'bilibili-metadata.json'
    out.write_text(json.dumps({'captured_at': datetime.datetime.now().astimezone().isoformat(),
                              'videos': rows}, ensure_ascii=False, indent=2), encoding='utf-8')

if __name__ == '__main__':
    main()
