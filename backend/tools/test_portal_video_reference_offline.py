"""Offline video-reference quality/security regression, no Portal or DB access.

CMD: python tools\\test_portal_video_reference_offline.py
"""
import ast
import re
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
source = ROOT / 'services' / 'portal_formats.py'
tree = ast.parse(source.read_text(encoding='utf-8'))
constants = {'_VIDEO_EMBED_RE', '_VIDEO_REFERENCE_MARKER',
             '_RELATED_POSTS_HEADING', '_TITLE_ANCHORED_VIDEO_EXTRACTOR'}
functions = {'youtube_watch_url', 'build_video_reference', 'clean_article_text'}
selected = [n for n in tree.body if (
    isinstance(n, ast.Assign) and any(isinstance(t,ast.Name) and t.id in constants for t in n.targets)
) or (isinstance(n,ast.FunctionDef) and n.name in functions)]
assert len(selected) == len(constants) + len(functions)
namespace = {
    're': re,
    'urlsplit': urlsplit,
    'normalize_title': lambda x:' '.join(x.split()).strip(),
    'check_post_url':lambda x: (_ for _ in ()).throw(ValueError('invalid Portal URL'))
        if not x.startswith('https://portal.tnut.edu.vn/#/home/listbaiviet/') else None,
}
exec(compile(ast.Module(body=selected, type_ignores=[]), str(source), 'exec'), namespace)
validate = namespace['youtube_watch_url']
build = namespace['build_video_reference']
clean = namespace['clean_article_text']
title = 'Hướng dẫn đăng ký học trên portal tại TNUT'
url = 'https://portal.tnut.edu.vn/#/home/listbaiviet/hd/page/1/baivietct/-4641017978014781735'
video_id = '7ujV0yw7OYc'
embed = f'https://www.youtube.com/embed/{video_id}?rel=0'
watch = f'https://www.youtube.com/watch?v={video_id}'
assert validate(embed) == watch
assert validate('https://www.youtube-nocookie.com/embed/'+video_id)==watch
print('PASS: trusted public YouTube iframe converted to canonical watch link')
for source_url in (
    'http://www.youtube.com/embed/'+video_id,
    'https://www.youtube.com.evil.example/embed/'+video_id,
    'https://evil.example/embed/'+video_id,
    'https://www.youtube.com/watch?v='+video_id,
    'https://www.youtube.com/embed/not-valid',
    'https://www.youtube.com:abc/embed/'+video_id,
):
    assert validate(source_url) is None, source_url
print('PASS: bad URL, unsupported path, invalid ID and spoofed host rejected')
text = build(title,url,[embed,embed,'https://untrusted.example/embed/'+video_id])
assert text.startswith('[VIDEO_REFERENCE_ONLY]')
assert watch in text and url in text
assert text.count('Liên kết video YouTube 1: ') == 1
assert 'Không suy đoán các bước' in text
assert len(text.encode('utf-8')) > 120
print('PASS: metadata-only snapshot contains verified URLs and non-inference warning')
assert build(title,url,['https://evil.example/embed/'+video_id]) is None
print('PASS: video-only references without trusted media are not imported')
related=title+' BÀI VIẾT LIÊN QUAN '+' '.join(['Hướng dẫn Xem hình thức thi']*7)
try:
    clean(title,related)
    raise AssertionError('sidebar should never become article prose')
except ValueError:
    pass
print('PASS: related-post-only article remains rejected as HTML text')

chatfile=ROOT/'routers'/'chat.py'
chattree=ast.parse(chatfile.read_text(encoding='utf-8'))
match=[n for n in chattree.body if isinstance(n,ast.FunctionDef) and n.name=='video_url_from_chunk']
assert len(match)==1
ns={'re':re}
exec(compile(ast.Module(body=match,type_ignores=[]),str(chatfile),'exec'),ns)
assert ns['video_url_from_chunk'](text)==watch
assert ns['video_url_from_chunk']('Liên kết video YouTube 1: '+watch) is None
assert ns['video_url_from_chunk']('[VIDEO_REFERENCE_ONLY]\nLiên kết video YouTube 1: https://evil.example/watch?v='+video_id) is None
print('PASS: only trusted marked video URL becomes a clickable citation link')

sync=(ROOT/'services'/'portal_auto_sync.py').read_text(encoding='utf-8')
llm=(ROOT/'services'/'rag_llm.py').read_text(encoding='utf-8')
front=(ROOT.parent/'frontend/src/pages/ChatPage.tsx').read_text(encoding='utf-8')
assert 'inspect_public_video_reference' in sync and 'VIDEO_REF' in sync
assert '[VIDEO_REFERENCE_ONLY]' in llm and 'transcript' in llm
assert 'source.video_url' in front and 'Xem video YouTube' in front
print('PASS: collector, RAG citation and frontend link are connected')
print('PASS: 7/7 offline checks')
