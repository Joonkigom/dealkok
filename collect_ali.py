"""딜콕 알리익스프레스 상품 자동 수집

알리 제휴(어필리에이트) API로 주제 키워드의 할인 상품을 찾아
data/ali.csv 에 쌓는다. (구글 시트와 같은 열 구성)
사이트와 텔레그램 발행은 시트 + data/ali.csv 를 함께 읽는다.

필요한 GitHub Secrets
  ALI_APP_KEY      : 알리 오픈 플랫폼 앱 키
  ALI_APP_SECRET   : 알리 오픈 플랫폼 앱 시크릿
  ALI_TRACKING_ID  : 알리 어필리에이트 트래킹 ID
"""
import csv
import hashlib
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

# ---------- 주제 설정 (여기만 바꾸면 주제가 바뀜) ----------
TOPIC = "자취·생활 꿀템"
KEYWORDS = [  # (사이트 카테고리, 알리 검색어)
    ("주방", "kitchen gadgets"),
    ("주방", "silicone kitchen utensils"),
    ("수납·정리", "storage organizer"),
    ("수납·정리", "drawer organizer"),
    ("청소", "cleaning brush"),
    ("욕실", "bathroom accessories"),
    ("생활용품", "home gadgets"),
    ("조명", "led night light"),
]
MIN_DISCOUNT = 30        # 할인율 % 이상
MIN_RATING = 90          # 만족도 % 이상
MIN_SOLD = 100           # 최근 판매량 이상
PRICE_MIN, PRICE_MAX = 2000, 60000   # 원
NEW_PER_RUN = 12         # 한 번에 새로 넣는 최대 상품 수
KEEP_MAX = 80            # 파일에 두는 최대 상품 수
DROP_AFTER_DAYS = 10     # 이 기간 동안 다시 안 잡힌 상품은 내림

OUT_PATH = os.environ.get("ALI_OUT", "data/ali.csv")
GATEWAY = "https://api-sg.aliexpress.com/sync"
COLUMNS = ["상품명", "카테고리", "현재가", "평소가", "수량", "단위", "이미지", "링크",
           "추천포인트", "가격이력", "노출", "등록일", "상품ID", "확인일", "출처"]
KST = timezone(timedelta(hours=9))
TODAY = datetime.now(KST).strftime("%Y-%m-%d")


# ---------- API ----------
def sign(params, secret):
    s = secret + "".join(f"{k}{params[k]}" for k in sorted(params)) + secret
    return hashlib.md5(s.encode("utf-8")).hexdigest().upper()


def call(method, **biz):
    params = {
        "method": method,
        "app_key": os.environ["ALI_APP_KEY"],
        "sign_method": "md5",
        "timestamp": str(int(time.time() * 1000)),
        "format": "json",
        "v": "2.0",
    }
    params.update({k: str(v) for k, v in biz.items() if v not in (None, "")})
    params["sign"] = sign(params, os.environ["ALI_APP_SECRET"])
    req = urllib.request.Request(GATEWAY, data=urllib.parse.urlencode(params).encode(),
                                 headers={"Content-Type": "application/x-www-form-urlencoded;charset=utf-8"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def find_products(res):
    """응답 구조가 조금 달라도 product 목록을 찾아낸다."""
    if isinstance(res, dict):
        if "error_response" in res:
            raise RuntimeError(res["error_response"])
        for k, v in res.items():
            if k == "product" and isinstance(v, list):
                return v
            got = find_products(v)
            if got is not None:
                return got
    return None


def search(keyword, page=1):
    res = call("aliexpress.affiliate.product.query",
               keywords=keyword, page_no=page, page_size=50,
               sort="LAST_VOLUME_DESC", target_currency="KRW", target_language="KO",
               ship_to_country="KR", tracking_id=os.environ["ALI_TRACKING_ID"],
               min_sale_price=PRICE_MIN, max_sale_price=PRICE_MAX)
    prods = find_products(res)
    if prods is None:
        print(f"[{keyword}] 상품 없음 또는 응답 확인 필요:", json.dumps(res, ensure_ascii=False)[:300])
        return []
    return prods


# ---------- 정리 ----------
def n(v):
    s = "".join(ch for ch in str(v or "") if ch.isdigit() or ch == ".")
    try:
        return float(s) if s else 0.0
    except ValueError:
        return 0.0


def to_row(p, cat):
    now = round(n(p.get("target_sale_price") or p.get("sale_price")))
    was = round(n(p.get("target_original_price") or p.get("original_price")))
    pct = n(p.get("discount")) or (round((1 - now / was) * 100) if was > now > 0 else 0)
    rating = n(p.get("evaluate_rate"))
    sold = int(n(p.get("lastest_volume")))
    link = p.get("promotion_link") or ""
    pid = str(p.get("product_id") or "")
    if not (pid and link and now and PRICE_MIN <= now <= PRICE_MAX):
        return None
    if pct < MIN_DISCOUNT or (rating and rating < MIN_RATING) or sold < MIN_SOLD:
        return None
    title = " ".join(str(p.get("product_title", "")).split())
    if len(title) > 60:
        title = title[:58].rstrip() + "…"
    point = f"최근 {sold:,}개 판매"
    if rating:
        point += f" · 만족도 {rating:g}%"
    return {
        "상품명": title, "카테고리": cat, "현재가": str(now), "평소가": str(was or ""),
        "수량": "1", "단위": "개", "이미지": p.get("product_main_image_url", ""),
        "링크": link, "추천포인트": point, "가격이력": str(now), "노출": "Y",
        "등록일": TODAY, "상품ID": pid, "확인일": TODAY, "출처": "알리",
        "_score": pct * 2 + min(sold, 5000) / 100,
    }


def load_rows():
    try:
        with open(OUT_PATH, encoding="utf-8") as f:
            return {r["상품ID"]: r for r in csv.DictReader(f) if r.get("상품ID")}
    except FileNotFoundError:
        return {}


def save_rows(rows):
    os.makedirs(os.path.dirname(OUT_PATH) or ".", exist_ok=True)
    with open(OUT_PATH, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def merge(old, found):
    """기존 상품은 가격 갱신(링크는 처음 것 유지), 새 상품은 점수 높은 순으로 일부만 추가."""
    new = []
    for pid, r in found.items():
        if pid in old:
            o = old[pid]
            hist = [h for h in o.get("가격이력", "").split("|") if h]
            if not hist or hist[-1] != r["현재가"]:
                hist.append(r["현재가"])
            o.update({"현재가": r["현재가"], "평소가": r["평소가"] or o.get("평소가", ""),
                      "추천포인트": r["추천포인트"], "이미지": r["이미지"] or o.get("이미지", ""),
                      "가격이력": "|".join(hist[-30:]), "확인일": TODAY})
        else:
            new.append(r)
    new.sort(key=lambda r: -r["_score"])
    for r in new[:NEW_PER_RUN]:
        old[r["상품ID"]] = r
    cutoff = (datetime.now(KST) - timedelta(days=DROP_AFTER_DAYS)).strftime("%Y-%m-%d")
    rows = [r for r in old.values() if r.get("확인일", "") >= cutoff]
    rows.sort(key=lambda r: (r.get("확인일", ""), r.get("등록일", "")), reverse=True)
    return rows[:KEEP_MAX], min(len(new), NEW_PER_RUN)


def main():
    missing = [k for k in ("ALI_APP_KEY", "ALI_APP_SECRET", "ALI_TRACKING_ID") if not os.environ.get(k)]
    if missing:
        print("알리 API 키가 아직 없어 수집을 건너뜁니다:", ", ".join(missing))
        return 0
    found, errors = {}, 0
    for cat, kw in KEYWORDS:
        try:
            prods = search(kw)
        except Exception as e:
            errors += 1
            print(f"[{kw}] 호출 실패:", e)
            continue
        ok = 0
        for p in prods:
            r = to_row(p, cat)
            if r and r["상품ID"] not in found:
                found[r["상품ID"]] = r
                ok += 1
        print(f"[{kw}] 받은 상품 {len(prods)}개, 조건 맞는 상품 {ok}개")
        time.sleep(1)
    if errors == len(KEYWORDS):
        print("모든 호출이 실패했습니다. 키와 트래킹 ID를 확인하세요.")
        return 1
    rows, added = merge(load_rows(), found)
    save_rows(rows)
    print(f"완료: 새 상품 {added}개, 파일 상품 {len(rows)}개 ({TOPIC})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
