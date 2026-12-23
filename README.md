# kumc-jeonlab.github.io

Jeon Lab 웹사이트입니다. 내용은 Notion에서 고치고, 이 저장소는 몇 시간에 한 번 Notion의 "공개" 항목을 읽어 사이트를 갱신합니다.

- `index.html`: 디자인
- `data.json`, `img/`: Notion에서 가져온 내용과 사진. 자동으로 덮어쓰므로 직접 고치지 않습니다.
- `sync/notion_sync.py`: Notion을 읽는 프로그램
- `.github/workflows/notion.yml`: 예약 실행 설정 (매시 17분으로 적혀 있으나 GitHub 사정으로 몇 시간에 한 번 실행됨)

바로 갱신하려면 Actions에서 "사이트 갱신"을 고르고 Run workflow를 누릅니다.

문제가 생기면 사이트는 마지막으로 성공한 상태로 유지되고, Issues에 이유가 올라옵니다. 알림을 받으려면 이 저장소를 Watch로 설정합니다.

Notion token은 저장소의 Secret `NOTION_TOKEN`에만 넣습니다.
