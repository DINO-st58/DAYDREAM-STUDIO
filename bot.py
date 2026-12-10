"""
DAYDREAM STUDIO 네이버 블로그 -> 디스코드 새 글 알림 봇

- 네이버 블로그 RSS를 주기적으로 확인해서 새 글이 있으면 디스코드 채널에 전송합니다.
- 외부 라이브러리 설치 없이 파이썬 3.8+ 기본 라이브러리만으로 동작합니다.
- 디스코드 웹훅 방식이라 봇 토큰/초대 과정이 필요 없습니다.

사용법:
    1) 아래 설정(NAVER_BLOG_ID, DISCORD_WEBHOOK_URL)을 채우거나 환경변수로 지정
    2) python bot.py            -> 계속 실행 (CHECK_INTERVAL초마다 확인)
       python bot.py --once     -> 한 번만 확인하고 종료 (cron / GitHub Actions용)
"""

import email.utils
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import timezone
from pathlib import Path

# ===================== 설정 =====================
# 네이버 블로그 주소가 https://blog.naver.com/abc123 이면 아이디는 abc123
NAVER_BLOG_ID = os.environ.get("NAVER_BLOG_ID", "여기에_블로그_아이디")

# 디스코드: 채널 설정 > 연동 > 웹훅 > 새 웹훅 > 웹훅 URL 복사
DISCORD_WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL", "여기에_웹훅_URL")

# 새 글 확인 주기 (초). 너무 짧게 잡지 마세요. 기본 10분
CHECK_INTERVAL = int(os.environ.get("CHECK_INTERVAL", "600"))

# 본문 미리보기 글자 수
SUMMARY_LENGTH = int(os.environ.get("SUMMARY_LENGTH", "200"))

# 안내 메시지 / 표시 이름
NOTICE_MESSAGE = "DAYDREAM STUDIO에 새 글이 업로드 되었습니다!"
BOT_NAME = "DAYDREAM STUDIO"

# 임베드 색상 (16진수)
EMBED_COLOR = 0x7C83FD

# 이미 보낸 글을 기록하는 파일
STATE_FILE = Path(__file__).with_name("sent_posts.json")
# ================================================

RSS_URL = f"https://rss.blog.naver.com/{NAVER_BLOG_ID}.xml"
USER_AGENT = "Mozilla/5.0 (compatible; DaydreamBlogBot/1.0)"


def log(msg: str) -> None:
    print(time.strftime("[%Y-%m-%d %H:%M:%S]"), msg, flush=True)


def clean_text(raw: str) -> str:
    """HTML 태그 제거 + 엔티티 변환 + 공백 정리"""
    text = re.sub(r"<[^>]+>", " ", raw or "")
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def find_thumbnail(raw: str):
    match = re.search(r'<img[^>]+src=["\']([^"\']+)["\']', raw or "", re.I)
    if not match:
        return None
    url = html.unescape(match.group(1))
    return url if url.startswith("http") else None


def fetch_posts():
    """RSS에서 글 목록을 가져옵니다. (최신 글이 앞에 옴)"""
    req = urllib.request.Request(RSS_URL, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=20) as res:
        data = res.read()

    root = ET.fromstring(data)
    posts = []
    for item in root.iter("item"):
        title = clean_text(item.findtext("title") or "")
        link = (item.findtext("link") or "").strip().split("?")[0]  # 추적 파라미터 제거
        raw_desc = item.findtext("description") or ""
        if not link:
            continue

        timestamp = None
        pub = item.findtext("pubDate")
        if pub:
            try:
                timestamp = (
                    email.utils.parsedate_to_datetime(pub)
                    .astimezone(timezone.utc)
                    .isoformat()
                )
            except (TypeError, ValueError):
                pass

        summary = clean_text(raw_desc)
        if len(summary) > SUMMARY_LENGTH:
            summary = summary[:SUMMARY_LENGTH].rstrip() + "..."

        posts.append(
            {
                "title": title or "(제목 없음)",
                "link": link,
                "summary": summary,
                "thumbnail": find_thumbnail(raw_desc),
                "timestamp": timestamp,
            }
        )
    return posts


def send_to_discord(post: dict) -> None:
    embed = {
        "title": post["title"][:256],
        "url": post["link"],
        "description": post["summary"] or "내용 미리보기가 없습니다.",
        "color": EMBED_COLOR,
    }
    if post["thumbnail"]:
        embed["image"] = {"url": post["thumbnail"]}
    if post["timestamp"]:
        embed["timestamp"] = post["timestamp"]

    payload = {
        "username": BOT_NAME,
        "content": f"{NOTICE_MESSAGE}\n{post['link']}",
        "embeds": [embed],
    }
    req = urllib.request.Request(
        DISCORD_WEBHOOK_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20):
        pass


def load_state():
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            log("sent_posts.json을 읽지 못했습니다. 새로 시작합니다.")
    return None


def save_state(links) -> None:
    STATE_FILE.write_text(
        json.dumps(links[-300:], ensure_ascii=False, indent=2), encoding="utf-8"
    )


def check_once() -> None:
    posts = fetch_posts()
    sent = load_state()

    # 첫 실행: 기존 글은 알리지 않고 기록만 해둡니다 (예전 글 도배 방지)
    if sent is None:
        save_state([p["link"] for p in reversed(posts)])
        log(f"첫 실행입니다. 기존 글 {len(posts)}개를 기록만 했습니다.")
        return

    new_posts = [p for p in reversed(posts) if p["link"] not in sent]
    if not new_posts:
        log("새 글 없음")
        return

    for post in new_posts:  # 오래된 글부터 순서대로
        try:
            send_to_discord(post)
        except urllib.error.HTTPError as e:
            log(f"디스코드 전송 실패 ({e.code}): {post['title']}")
            if e.code == 429:
                time.sleep(5)
            break  # 실패한 글은 기록하지 않아 다음 확인 때 다시 시도
        except urllib.error.URLError as e:
            log(f"디스코드 연결 실패: {e.reason}")
            break
        sent.append(post["link"])
        save_state(sent)
        log(f"전송 완료: {post['title']}")
        time.sleep(1)


def main() -> None:
    if "여기에" in NAVER_BLOG_ID or "여기에" in DISCORD_WEBHOOK_URL:
        sys.exit("NAVER_BLOG_ID와 DISCORD_WEBHOOK_URL을 먼저 설정해 주세요.")

    run_once = "--once" in sys.argv
    log(f"시작: {RSS_URL}")
    while True:
        try:
            check_once()
        except Exception as e:  # 네트워크 오류 등으로 봇이 죽지 않게
            log(f"오류: {e}")
        if run_once:
            break
        time.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    main()
