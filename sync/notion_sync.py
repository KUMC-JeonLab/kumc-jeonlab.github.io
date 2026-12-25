"""Notion에서 "공개"를 켠 내용만 읽어 data.json과 img/를 갱신한다.

고장에 견디는 원칙
- Notion에 연결하지 못하면 아무 파일도 바꾸지 않는다. 사이트는 마지막으로 성공한 상태로 남는다.
- 표나 페이지 하나를 읽지 못하면 그 부분만 이전 내용을 쓰고 나머지는 갱신한다.
- 항목 하나에 문제가 있으면 그 항목만 뺀다.
- 칸은 이름이 아니라 Notion이 붙인 ID로 찾는다(sync/columns.json). 그래서 칸 이름을 바꾸어도 된다.
- Python 기본 기능만 쓴다. 사진을 줄이는 Pillow가 없으면 새 사진만 다음 갱신으로 미룬다.

이 저장소의 실행 기록은 누구나 볼 수 있으므로, 기록에는 개수와 칸 이름만 남기고 내용은 남기지 않는다.
"""
import copy
import hashlib
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

try:
    from PIL import Image, ImageOps
except ImportError:
    Image = None
try:
    from pillow_heif import register_heif_opener
    register_heif_opener()  # iPhone 사진(HEIC)
except ImportError:
    pass

ROOT = Path(__file__).resolve().parent.parent
API = "https://api.notion.com/v1/"
API_VERSION = "2025-09-03"
MAX_FILE = 30 * 1024 * 1024

# 표 이름: (Notion ID, 사이트에 나오려면 채워야 하는 칸, 그 밖에 읽는 칸). 필수 칸은 Notion의 "상태" 칸과 같아야 한다.
TABLES = {
    "Members": ("43e22ff8-bd92-81b6-abe4-000b33a4e1e5", ["Name", "Group", "Period"],
                ["Position", "Research Field", "Email", "Photo", "Order", "Current Position"]),
    "Publications": ("43e22ff8-bd92-816c-98ee-000b115b3996", ["Title", "Year", "Authors", "Journal"],
                     ["No.", "Type", "Citation", "Link", "Selected", "Figure"]),
    "News": ("43e22ff8-bd92-816c-8c0d-000bc5b5c6df", ["Title"], ["Date", "Category", "Source", "Link", "Photo"]),
    "Gallery": ("43e22ff8-bd92-818a-a78d-000bf8326187", ["Caption", "Photo"],
                ["Date", "Order", "홈에 표시", "Gallery only"]),
    "Patents": ("43e22ff8-bd92-81d1-924e-000b57c7d818", ["Title", "Year", "Inventors", "Number"], []),
    "Research Topics": ("43e22ff8-bd92-81bf-b09f-000be1ab84b7", ["Title", "Summary", "Description", "Image"], ["Order"]),
    "Research Details": ("43e22ff8-bd92-81ca-b0d4-000bea233fe0",
                         ["Title", "Topic", "Main research", "Key technologies"], ["Figure", "Order"]),
    "Jobs": ("43f22ff8-bd92-814a-bcca-000ba02d4a44", ["Position", "Description", "What we look for"], ["Order", "Draft"]),
    "Banners": ("43e22ff8-bd92-8175-b47e-000ba3ab0abd", ["Place"], ["Text", "Photo"]),
}
NEVER_EMPTY = ["Members", "Publications", "Research Topics"]
PAGES = {
    "Principal Investigator": "43e22ff8bd92817d8fb2e741bcaaefdc",
    "Research": "43e22ff8bd928160b943ee40d921526a",
    "Contact": "43e22ff8bd9281d0ae48d694cab71bbe",
}
GROUP_ORDER = ["Research Professor", "Graduate Student", "Intern", "Administrative Staff"]
FILES = {"Photo", "Figure", "Image"}
CHECKS = {"공개", "Selected", "홈에 표시", "Gallery only", "Draft"}


class SyncError(Exception):
    """사이트를 바꾸지 않고 멈춰야 하는 문제"""


class PartError(Exception):
    """표나 페이지 하나를 읽지 못함. 그 부분만 이전 내용을 쓴다."""


# ---------- Notion 읽기 ----------

def fetch(request):
    for wait in (2, 5, 15, 30, None):
        try:
            with urllib.request.urlopen(request, timeout=60) as r:
                body = r.read(MAX_FILE + 1)
            if len(body) > MAX_FILE:
                raise PartError("30 MB보다 큰 파일입니다")
            return body
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise SyncError("Notion token이 맞지 않습니다 (401). GitHub Secret NOTION_TOKEN을 확인하십시오")
            if e.code in (403, 404):
                raise PartError(f"Notion이 접근을 허용하지 않습니다 ({e.code})")
            if e.code != 429 and e.code < 500:
                raise PartError(f"Notion 응답 오류 ({e.code})")
            if wait is None:
                raise SyncError(f"Notion이 응답하지 않습니다 ({e.code})")
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if wait is None:
                raise SyncError("Notion에 연결하지 못했습니다")
        time.sleep(wait)


def call(method, path, body=None):
    return json.loads(fetch(urllib.request.Request(
        API + path, method=method, data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + os.environ["NOTION_TOKEN"], "Notion-Version": API_VERSION,
                 "Content-Type": "application/json"})))


def download(url):
    return fetch(urllib.request.Request(url))


def plain(rich):
    return "".join(t["plain_text"] for t in rich or []).replace("<br />", "\n").replace("<br>", "\n").strip()


def value(prop):
    kind, v = prop["type"], prop[prop["type"]]
    if kind in ("title", "rich_text"):
        return plain(v)
    if kind in ("select", "status"):
        return v["name"].strip() if v else ""
    if kind == "multi_select":
        return ", ".join(o["name"] for o in v)
    if kind == "date":
        return v["start"][:10] if v else ""
    if kind == "files":
        return [f[f["type"]]["url"] for f in v if "url" in f.get(f.get("type"), {})]
    if kind == "checkbox":
        return v is True
    return "" if v is None else str(int(v) if isinstance(v, float) and v.is_integer() else v).strip()


def clean(row):
    """칸의 종류가 바뀌어도 아래 코드가 기대하는 모양으로 맞춘다."""
    for c, v in row.items():
        if c in FILES:
            row[c] = v if isinstance(v, list) else []
        elif c in CHECKS:
            row[c] = v is True
        elif not isinstance(v, str):
            row[c] = ""
    return row


def read_table(name, columns):
    """공개를 켠 줄 가운데 필수 칸이 모두 찬 줄과, 빠진 줄의 수를 돌려준다."""
    ident, required, others = TABLES[name]
    now = {p["id"]: n for n, p in call("GET", f"data_sources/{ident}")["properties"].items()}
    ids = {v: k for k, v in now.items()}
    saved = columns.get(name, {})
    use = {c: saved[c] if saved.get(c) in now else ids.get(c) for c in ["공개"] + required + others}
    lost = [c for c, i in use.items() if not i]
    if lost:
        raise PartError(f"칸이 없어졌습니다: {', '.join(lost)}")
    pages, rows, missing, cursor = [], [], 0, None
    while True:
        body = {"page_size": 100, "filter": {"property": use["공개"], "checkbox": {"equals": True}}}
        if cursor:
            body["start_cursor"] = cursor
        got = call("POST", f"data_sources/{ident}/query", body)
        pages += got["results"]
        cursor = got.get("next_cursor") if got.get("has_more") else None
        if not cursor:
            break
    # Notion이 주는 순서는 정해져 있지 않으므로, 순서가 같은 항목이 갱신 때마다 뒤바뀌지 않게 한다
    for page in sorted(pages, key=lambda p: (p["created_time"], p["id"])):
        try:
            props = {p["id"]: p for p in page["properties"].values()}
            row = clean({c: value(props[i]) for c, i in use.items()})
        except (KeyError, TypeError, ValueError, AttributeError):
            missing += 1
            continue
        if not row["공개"]:
            continue
        if all(row[c] for c in required):
            rows.append(row)
        else:
            missing += 1
    if name in NEVER_EMPTY and not rows:
        raise PartError("공개할 항목이 하나도 없습니다. 실수일 수 있어 이전 내용을 두었습니다")
    columns[name] = use
    return rows, missing


def read_blocks(ident):
    out, cursor = [], None
    while True:
        got = call("GET", f"blocks/{ident}/children?page_size=100" + (f"&start_cursor={cursor}" if cursor else ""))
        for b in got["results"]:
            if b["type"] in ("column_list", "column"):
                out += read_blocks(b["id"])
            else:
                out.append(b)
        cursor = got.get("next_cursor") if got.get("has_more") else None
        if not cursor:
            return out


# ---------- 글 페이지 ----------

def text(b):
    return plain(b[b["type"]].get("rich_text"))


def links(b):
    return [t["href"] for t in b[b["type"]].get("rich_text") or [] if t.get("href")]


def styled(b):
    """굵은 글자는 **, 기울임은 *로 표시한다 (index.html이 다시 모양으로 바꾼다)."""
    out = ""
    for t in b[b["type"]].get("rich_text") or []:
        s, a = t["plain_text"], t.get("annotations", {})
        mark = "**" if a.get("bold") else "*" if a.get("italic") else ""
        core = s.strip()
        out += s.replace(core, mark + core + mark, 1) if mark and core else s
    return out.strip()


def is_heading(b, word=None):
    return b["type"].startswith("heading_") and (word is None or text(b).lower() == word.lower())


def is_bullet(b):
    return b["type"] in ("bulleted_list_item", "numbered_list_item")


def page_body(blocks):
    """맨 위의 메뉴 줄과 빈 줄을 뺀다."""
    return [b for b in blocks if b["type"] == "image" or (
        isinstance(b[b["type"]], dict) and text(b) and not (text(b).startswith("Home") and "|" in text(b)))]


def split_sections(blocks):
    """소제목마다 나눈다. 첫 소제목 앞은 '' 아래에 둔다."""
    parts, now = {"": []}, ""
    for b in blocks:
        if is_heading(b):
            now = text(b)
            parts.setdefault(now, [])
        else:
            parts[now].append(b)
    return parts


def section(parts, word):
    for k, v in parts.items():
        if k.lower() == word.lower():
            return v
    raise PartError(f"소제목 '{word}'이 없습니다")


def image_url(b):
    return b["image"][b["image"]["type"]]["url"]


DATED = re.compile(r"^((?:19|20)\d\d(?:\.\d{1,2})?(?:\s*[–~-]\s*(?:(?:19|20)\d\d(?:\.\d{1,2})?|present|current))?)\s+(.+)$",
                   re.I | re.S)


def parse_pi(blocks, photo):
    B = page_body(blocks)
    heads = [i for i, b in enumerate(B) if is_heading(b)]
    if len(heads) < 2:
        raise PartError("이름과 경력 소제목을 찾지 못했습니다")
    name, intro = text(B[heads[0]]), B[heads[0] + 1:heads[1]]
    role = next((text(b) for b in intro if b["type"] == "paragraph" and "@" not in text(b)), "")
    scholar = next((u for b in B for u in links(b) if "scholar.google" in u), "")
    if not role or not scholar:
        raise PartError("직함 또는 Google Scholar 링크를 찾지 못했습니다")
    body = [["h2", name], ["p", "**" + role.replace("\n", "**\n", 1) if "\n" in role else f"**{role}**"],
            ["link", "Google Scholar", scholar]]
    for b in B[heads[1]:]:
        if is_heading(b):
            body.append(["h3", text(b)])
        elif b["type"] != "image":
            m = DATED.match(text(b))
            body.append(["li", f"**{m[1]}** {m[2]}" if m else text(b), ""])
    images = [image_url(b) for b in B if b["type"] == "image"]
    return {"photo": photo(images[0]) if images else "", "body": body}


def parse_research(blocks, photo):
    parts = split_sections(page_body(blocks))
    intro = next((text(b) for b in parts[""] if b["type"] == "paragraph"), "")
    background = [["img", photo(image_url(b))] if b["type"] == "image" else ["p", styled(b)]
                  for b in section(parts, "Background")]
    selected = [["li", styled(b), next(iter(links(b)), "")] for b in section(parts, "Selected Work") if is_bullet(b)]
    # 소속 센터: 링크가 걸린 첫 줄이 이름, 글이 설명, "제목: 내용" 목록이 아래의 칸이 된다.
    # 문단 안의 줄 바꿈(Shift+Enter)은 사이트에서도 그 자리에서 줄이 바뀐다.
    # 소제목 아래를 비우면 사이트에서 빠진다
    part = section(parts, "Affiliated Center")
    head = next((b for b in part if b["type"] == "paragraph" and links(b)), None)
    center = None
    if head:
        facts = [text(b).partition(":") for b in part if is_bullet(b)]
        center = {"name": text(head), "link": links(head)[0],
                  "text": "\n\n".join(text(b) for b in part if b["type"] == "paragraph" and b is not head),
                  "facts": [[k.strip(), v.strip()] if v.strip() else ["", (k + colon).strip()] for k, colon, v in facts]}
    if not intro or not background:
        raise PartError("소개 문장 또는 Background 내용이 없습니다")
    return {"intro": intro, "background": [b for b in background if b[1]], "selected": selected, "center": center}


def parse_contact(blocks):
    parts = split_sections(page_body(blocks))
    address = [b for b in section(parts, "Address") if b["type"] == "paragraph"]
    maps = [u for b in address for u in links(b) if "google" in u or "goo.gl" in u]
    lines = [text(b) for b in address if not links(b)]
    hangul = re.compile("[가-힣]")
    english = "\n".join(s for s in lines if not hangul.search(s))
    korean = "\n".join(s for s in lines if hangul.search(s))
    info = "\n".join(text(b) for b in section(parts, "Contact") if b["type"] == "paragraph")
    email = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", info)
    phone = re.search(r"\+?\d[\d ()-]{6,}\d", info)
    space = "\n".join(text(b) for b in section(parts, "Research Space") if b["type"] == "paragraph")
    if not (english and email and phone and maps):
        raise PartError("영문 주소, email, 전화번호, 지도 링크 가운데 빠진 것이 있습니다")
    return {"address": english, "korean": korean, "space": space, "email": email[0], "phone": phone[0], "map": maps[0]}


# ---------- 사진 ----------

class Photos:
    """Notion 파일 주소는 1시간 뒤 만료되므로 사진을 저장소에 복사한다. 이미 받은 사진은 다시 받지 않는다."""

    def __init__(self, known):
        self.known, self.new, self.skipped = known, {}, 0

    @staticmethod
    def key(url):
        parts = urlsplit(url).path.split("/")
        uuids = [p for p in parts if re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", p)]
        return uuids[-1] if uuids else hashlib.sha256(url.split("?")[0].encode()).hexdigest()[:32]

    def get(self, urls, width, fixed=None):
        url = urls if isinstance(urls, str) else next(iter(urls), "")
        if not url:
            return ""
        key = self.key(url)
        path = self.known.get(key)
        if path and (fixed is None or path == fixed) and (path in self.new or (ROOT / path).is_file()):
            return path
        path = fixed or f"img/{key.replace('-', '')}.jpg"
        if Image is None:
            self.skipped += 1
            return ""
        try:
            with Image.open(io.BytesIO(download(url))) as im:
                im = ImageOps.exif_transpose(im)
                if im.mode in ("RGBA", "LA", "P", "PA"):
                    im = im.convert("RGBA")
                    im = Image.alpha_composite(Image.new("RGBA", im.size, "white"), im)
                im = im.convert("RGB")
                im.thumbnail((width, width * 3), Image.LANCZOS)
                out = io.BytesIO()
                im.save(out, "JPEG", quality=86)  # 촬영 위치 같은 부가 정보는 저장하지 않는다
        except Exception:  # 지워진 사진, 사진이 아닌 파일, 손상된 파일: 이 사진만 건너뛴다
            self.skipped += 1
            return ""
        for other in [k for k, v in self.known.items() if v == path]:
            del self.known[other]
        self.new[path], self.known[key] = out.getvalue(), path
        return path


# ---------- data.json 만들기 ----------

def number(v, empty=float("inf")):
    try:
        return float(v)
    except ValueError:
        return empty


def year(v):
    found = re.search(r"\d{4}", v)
    return int(found[0]) if found else 0


def is_alumni(row):
    return "alum" in row["Group"].lower() or "졸업" in row["Group"]


def put_pi(d, blocks, photos):
    pi = parse_pi(blocks, lambda u: photos.get(u, 900))
    d["pages"]["Principal Investigator"] = pi
    d["contact"]["name"] = pi["body"][0][1]
    d["contact"]["role"] = pi["body"][1][1].split("\n")[0].replace("*", "")
    d["pages"]["Publications"]["body"] = [["link", "Google Scholar profile", pi["body"][2][2]]]


def put_research(d, blocks, photos):
    d["pages"]["Research"] = parse_research(blocks, lambda u: photos.get(u, 1448))


def put_contact(d, blocks, photos):
    c = parse_contact(blocks)
    d["contact"].update({k: c[k] for k in ("address", "korean", "space", "email", "phone")})
    d["home"]["map"] = c["map"]
    short = c["address"].replace(", Republic of Korea", "").replace(", Korea University", "\nKorea University")
    d["home"]["contact"] = [short, f"Email: {c['email']}\nTel: {c['phone']}"]


def put_members(d, rows, photos):
    people = sorted(rows, key=lambda r: number(r["Order"]))
    current = [r for r in people if not is_alumni(r)]
    current.sort(key=lambda r: GROUP_ORDER.index(r["Group"]) if r["Group"] in GROUP_ORDER else len(GROUP_ORDER))
    d["members"] = [{"Name": r["Name"], "Group": r["Group"], "Position": r["Position"], "Period": r["Period"],
                     "Field": r["Research Field"], "Email": r["Email"], "Photo": photos.get(r["Photo"], 600)}
                    for r in current]
    # Alumni 사진은 사이트에 쓰지 않으므로 받지도 않는다
    d["alumni"] = [{"Name": r["Name"], "Period": r["Period"], "Field": r["Research Field"],
                    "Now": r["Current Position"]} for r in people if is_alumni(r)]


def put_publications(d, rows, photos):
    papers = sorted(rows, key=lambda r: (-year(r["Year"]), -number(r["No."])))
    d["publications"] = [{"No": r["No."], "Type": r["Type"], "Year": r["Year"], "Title": r["Title"],
                          "Authors": r["Authors"], "Journal": r["Journal"], "Citation": r["Citation"],
                          "Link": r["Link"], "Order": len(papers) - i, "Selected": r["Selected"],
                          "Figure": photos.get(r["Figure"], 900)} for i, r in enumerate(papers)]


def put_news(d, rows, photos):
    d["news"] = [{"Date": r["Date"], "Category": r["Category"], "Title": r["Title"], "Source": r["Source"],
                  "Link": r["Link"], "Image": photos.get(r["Photo"], 900)}
                 for r in sorted(rows, key=lambda r: r["Date"], reverse=True)]


def put_gallery(d, rows, photos):
    rows = sorted(rows, key=lambda r: (r["Gallery only"], number(r["Order"])))
    shots = [{"Caption": r["Caption"], "Photo": photos.get(r["Photo"], 1200), "Date": r["Date"],
              "GalleryOnly": r["Gallery only"], "Home": r["홈에 표시"] and not r["Gallery only"]} for r in rows]
    d["gallery"] = [g for g in shots if g["Photo"]]


def put_patents(d, rows, photos):
    d["patents"] = [{k: r[k] for k in ("Year", "Title", "Inventors", "Number")}
                    for r in sorted(rows, key=lambda r: (-year(r["Year"]), -int("0" + re.sub(r"\D", "", r["Number"]))))]


def put_topics(d, rows, photos):
    before = {t["Title"]: t for t in d["home"]["topics"]}
    topics = [{"Title": r["Title"], "Text": r["Summary"], "Description": r["Description"],
               "Image": photos.get(r["Image"], 900) or before.get(r["Title"], {}).get("Image", "")}
              for r in sorted(rows, key=lambda r: number(r["Order"]))]
    d["home"]["topics"] = [t for t in topics if t["Image"]] or d["home"]["topics"]


def put_details(d, rows, photos):
    d["details"] = [{"Topic": r["Topic"], "Title": r["Title"], "Figure": photos.get(r["Figure"], 1200),
                     "Main": r["Main research"], "Key": r["Key technologies"]}
                    for r in sorted(rows, key=lambda r: number(r["Order"]))]


def put_jobs(d, rows, photos):
    """공개한 항목이 없으면 사이트에서 Jobs 메뉴가 사라진다."""
    d["jobs"] = [{"Position": r["Position"], "Draft": r["Draft"], "Description": r["Description"],
                  "Look": [s.strip() for s in r["What we look for"].split("\n") if s.strip()]}
                 for r in sorted(rows, key=lambda r: number(r["Order"]))]


def put_banners(d, rows, photos):
    places = {r["Place"]: r for r in rows}
    if "Home" in places:
        d["home"]["mission"] = places["Home"]["Text"] or d["home"]["mission"]
        # 링크를 보낼 때 뜨는 그림이 이 파일을 가리키므로 이름을 바꾸지 않는다
        photos.get(places["Home"]["Photo"], 2000, fixed="img/banner.jpg")
    for label, banner in d["banners"].items():
        row = places.get(label, {"Text": "", "Photo": []})
        banner["text"] = row["Text"] or banner["text"]
        banner["photo"] = photos.get(row["Photo"], 2000)
    below = places.get("Contact 아래 사진", {"Photo": []})
    d["contact"]["photo"] = photos.get(below["Photo"], 1600)


PUT = {"Members": put_members, "Publications": put_publications, "News": put_news, "Gallery": put_gallery,
       "Patents": put_patents, "Research Topics": put_topics, "Research Details": put_details, "Jobs": put_jobs,
       "Banners": put_banners, "Principal Investigator": put_pi, "Research": put_research, "Contact": put_contact}


def load(name):
    return json.loads((ROOT / name).read_text("utf-8"))


def dump(name, data):
    (ROOT / name).write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", "utf-8")


def main():
    site, known, columns = load("data.json"), load("sync/images.json"), load("sync/columns.json")
    before = set(known.values())
    photos = Photos(known)
    lines = ["| 표 | 사이트에 나온 항목 | 필수 칸이 비어 빠진 항목 |", "|---|---|---|"]
    problems = []
    for name in [*TABLES, *PAGES]:
        trial, mark = copy.deepcopy(site), (dict(photos.new), dict(photos.known))
        try:
            if name in TABLES:
                rows, missing = read_table(name, columns)
                PUT[name](trial, rows, photos)
                lines.append(f"| {name} | {len(rows)} | {missing} |")
            else:
                PUT[name](trial, read_blocks(PAGES[name]), photos)
            site = trial
        except SyncError:
            raise
        except Exception as e:  # 오류 내용에 Notion 글이 섞일 수 있어 우리가 쓴 설명만 남긴다
            photos.new, photos.known = mark
            problems.append(f"- {name}: {e if isinstance(e, PartError) else '예상하지 못한 모양 ' + type(e).__name__}")
    if len(problems) == len(TABLES) + len(PAGES):
        raise SyncError("Notion 페이지를 하나도 읽지 못했습니다. Notion 연결에 홈 페이지 접근 권한이 있는지 확인하십시오")

    # 여기까지 온 뒤에만 파일을 쓴다
    for path, data in photos.new.items():
        (ROOT / path).write_bytes(data)
    dump("data.json", site)
    dump("sync/columns.json", columns)
    result = (ROOT / "data.json").read_text("utf-8")
    keep = {p for p in before | set(photos.new) if json.dumps(p) in result}
    for path in (before | set(photos.new)) - keep:
        (ROOT / path).unlink(missing_ok=True)
    dump("sync/images.json", {k: v for k, v in sorted(photos.known.items()) if v in keep})

    if photos.skipped:
        why = "JPG나 PNG로 다시 올려 주십시오" if Image else "사진 처리 도구를 설치하지 못해 다음 갱신에 다시 시도합니다"
        lines += ["", f"새 사진 {photos.skipped}장을 넣지 못했습니다. {why}."]
    if problems:
        lines += ["", "아래 부분은 읽지 못해 이전 내용을 그대로 두었습니다. 나머지는 갱신했습니다.", *problems]
    return "\n".join(lines), bool(problems or photos.skipped)


if __name__ == "__main__":
    try:
        report, trouble = main()
    except SyncError as e:
        report, trouble = f"사이트를 바꾸지 않았습니다. {e}.", True
    print(report)
    if trouble:
        (ROOT / "problem.md").write_text(report + "\n", "utf-8")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(report + "\n")
