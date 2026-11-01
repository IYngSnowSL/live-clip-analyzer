"""Render captured research metadata into the handoff Markdown documents."""
import collections
import csv
import datetime as dt
import json
from pathlib import Path

BASE = Path(__file__).resolve().parent

def read(name):
    recent = BASE / 'recheck-2026-10-31' / name
    source = recent if name in {'local-model-scan.json', 'local-model-classified.json'} and recent.exists() else BASE / name
    return json.loads(source.read_text(encoding='utf-8'))

def cell(value):
    return str(value).replace('|', '\\|').replace('\n', ' ').replace('\r', ' ')

def replace_block(text, name, table):
    start = '<!-- ' + name + ' -->'
    end = '<!-- END_' + name + ' -->'
    a = text.index(start) + len(start)
    b = text.find(end, a)
    if b < 0:
        return text[:a] + '\n\n' + table + '\n\n' + end + text[a:]
    return text[:a] + '\n\n' + table + '\n\n' + text[b:]

def main():
    scan = read('local-model-scan.json')
    rows = read('local-model-classified.json')
    total = sum(item['files_seen'] for item in scan['results'])
    table = '| 磁盘 | 枚举文件数 | 枚举目录数 | 模型候选文件 | 读取失败记录 | 跳过目录重解析点 |\n|---|---:|---:|---:|---:|---:|'
    for item in scan['results']:
        table += '\n| ' + ' | '.join(map(str, [item['root'], item['files_seen'], item['directories_seen'], len(item['candidates']), len(item['errors']), len(item['reparse_directories'])])) + ' |'
    table += f'\n\n最终枚举 {total:,} 个文件，筛出 {len(rows):,} 个候选。统计以扩展扫描为准，不把第一轮与补充轮相加。'
    path = BASE / 'local-model-inventory.md'
    text = replace_block(path.read_text(encoding='utf-8'), 'COVERAGE', table)
    core_classes = {'speech_recognition_weight','speech_pipeline_auxiliary','audio_separation_or_denoise','background_removal','comfyui_text_encoder_not_chat_deployment','image_generation_component'}
    core = '| 实际文件路径 | 字节数 | GiB |\n|---|---:|---:|'
    for row in rows:
        if row['classification'] in core_classes:
            core += f"\n| `{cell(row['path'])}` | {row['bytes']:,} | {row['bytes']/2**30:.4f} |"
    text = replace_block(text, 'CORE_FILES', core)
    groups = collections.defaultdict(list)
    for row in rows:
        if row['classification'] in {'application_bundled_model_candidate','proprietary_or_specialized_model_candidate','proprietary_format_or_tokenizer_candidate'}:
            p = Path(row['path'])
            parts = p.parts
            depth = 7 if len(parts)>6 and parts[1].lower() == 'users' else 3
            groups[str(Path(*parts[:depth]))].append(row)
    grouped = '| 目录族（详见 CSV） | 候选文件数 | 合计 MiB |\n|---|---:|---:|'
    for directory, items in sorted(groups.items()):
        grouped += f"\n| `{cell(directory)}` | {len(items)} | {sum(item['bytes'] for item in items)/2**20:.2f} |"
    path.write_text(replace_block(text, 'APP_GROUPS', grouped), encoding='utf-8')
    uses = ['优先：4B/9B 对照方法','备选：中文 ASR 部署','优先：Ollama 入门与模型目录',
            'ASR 升级备选，标题速度未经本机验证','ASR 备选，旧教程须核对版本',
            '优先：Whisper 与本地文本模型串联','补充：小模型比较方法',
            '高成本参考，不作 8GB 可用保证','未来视觉扩展，不列为首轮必装','字幕工具工程实现参考']
    videos = read('bilibili-metadata.json')['videos']
    table = '| 视频 | UP 主 | 发布日（北京时间） | 本项目阅读目的 |\n|---|---|---|---|'
    for item, usage in zip(videos, uses):
        date = dt.datetime.fromtimestamp(item['pubdate'], dt.timezone(dt.timedelta(hours=8))).date()
        table += f"\n| [{cell(item['title'])}]({item['video_url']}) | {cell(item['author'])} | {date} | {usage} |"
    survey = BASE / 'model-survey.md'
    text = replace_block(survey.read_text(encoding='utf-8'), 'BILIBILI_TABLE', table)
    data = read('github-metadata.json')
    fields = ['requested_repo','full_name','html_url','stargazers_count','forks_count','open_issues_count','language','license_spdx','pushed_at','archived','http_status','error_type']
    with (BASE/'github-metadata.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for item in data['repos']:
            row = {key:item.get(key) for key in fields}
            row['license_spdx'] = (item.get('license') or {}).get('spdx_id')
            writer.writerow(row)
    table = '| 仓库 | Star | 语言 | API 许可证标识 | 最近推送 UTC | 状态提示 |\n|---|---:|---|---|---|---|'
    for item in data['repos']:
        if not item.get('full_name'):
            continue
        date = (item.get('pushed_at') or '')[:10]
        note = '已归档' if item.get('archived') else ('超过一年未推送，复核维护状态' if date and date < '2025-10-30' else '未标记归档')
        table += f"\n| [{item['full_name']}]({item['html_url']}) | {item['stargazers_count']} | {item.get('language') or '未检测'} | {(item.get('license') or {}).get('spdx_id') or 'API 未识别，需看具体许可证'} | {date} | {note} |"
    survey.write_text(replace_block(text, 'GITHUB_TABLE', table), encoding='utf-8')
    print(json.dumps({'files_scanned':total,'candidates':len(rows),'bilibili':len(videos),
          'github_verified':sum(bool(item.get('full_name')) for item in data['repos'])}))

if __name__ == '__main__':
    main()
