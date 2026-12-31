import sys
sys.path.insert(0, r'C:\Users\user\.claude\projects\C--Users-user-Magicsearch\backend')
from main import search_youtube, _is_relevant_video

videos = search_youtube('Joe Diamond', 'es', 18, 1)
print(f'count: {len(videos)}')
for v in videos[:15]:
    rel = _is_relevant_video('Joe Diamond', v.title, v.snippet)
    print(f'  rel={rel} | {v.title[:100]}')
    print(f'    url={v.url}')
