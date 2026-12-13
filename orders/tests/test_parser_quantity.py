"""앞 바퀴들의 주문 글 한 표(#313~#315·#321·#322·#329~#331) — 두 단가표 예. DB·네트워크 없음.

모르는 글은 막고, 틀린 수량이나 빠진 품목으로 확인되지 않는다.
"""

from __future__ import annotations

import pytest

from orders import parser as P

PRICE_LISTS = {
    "agri": [
        {"code": "S1", "name": "상토", "spec": "50L", "unit": "포"},
        {"code": "N1", "name": "비료", "spec": "20kg", "unit": "포"},
        {"code": "F1", "name": "들찬 복합비료 21-17-17", "spec": "20kg", "unit": "포"},
        {"code": "M1", "name": "멀칭비닐", "spec": "0.02x90", "unit": "롤"},
        {"code": "K1", "name": "말뚝", "spec": "", "unit": "개"},
        {"code": "G1", "name": "고토", "spec": "20kg", "unit": "포"},
    ],
    "office": [
        {"code": "P1", "name": "복사지", "spec": "80g", "unit": "박스"},
        {"code": "W1", "name": "생수", "spec": "500ml", "unit": "병"},
        {"code": "B1", "name": "볼펜", "spec": "", "unit": "EA"},
        {"code": "H1", "name": "호치키스", "spec": "", "unit": "개"},
    ],
}

# (단가표, 글, 줄들 (품목, 수량, 단위), 확인이 막히는가)
OK, BLOCKED = False, True
ANY: list[tuple[object, ...]] = []  # 줄 꼴은 보지 않고 막힘만 본다
VAGUE = [{"pattern": "약", "candidates": [], "why": "약 이름 없음"}]

CASES = [
    # 소수는 한 수(#313)
    ("agri", "상토 0.5포", [("S1", 0.5, "포")], OK),
    ("agri", "상토 1.5포", [("S1", 1.5, "포")], OK),
    ("agri", "1.5포", [(None, 1.5, "포")], BLOCKED),
    ("office", "복사지 0.5박스", [("P1", 0.5, "박스")], OK),
    # 단위 없는 소수·길이 치수는 규격이다
    ("office", "볼펜 0.7 10EA", [("B1", 10, "EA")], OK),
    ("office", "볼펜 0.5mm 10EA", [("B1", 10, "EA")], OK),
    ("agri", "상토 1.5", [("S1", None, None)], BLOCKED),
    ("agri", "0.02x90 2롤", [(None, 2, "롤")], BLOCKED),
    ("agri", "멀칭비닐 0.02x90 2롤", [("M1", 2, "롤")], OK),
    # 숫자 뒤 부탁 말·품목 이름은 단위가 아니다(#314)
    ("agri", "상토 10해주세요", [("S1", 10, "포")], OK),
    ("agri", "상토 10줘", [("S1", 10, "포")], OK),
    ("agri", "상토 10드려요", [("S1", 10, "포")], OK),
    ("agri", "상토 10부탁해요", [("S1", 10, "포")], OK),
    ("agri", "상토 10내일 보내주세요", [("S1", 10, "포")], OK),
    ("agri", "상토 10해주세요 비료 5포", [("S1", 10, "포"), ("N1", 5, "포")], OK),
    # 앞 수량이 뒤 품목 이름을 빌리지 않는다(#335)
    ("agri", "10말뚝 5", [(None, 10, None), ("K1", 5, "개")], BLOCKED),
    ("agri", "상토 10말뚝 5", [("S1", 10, "포"), ("K1", 5, "개")], OK),
    # 적은 단위는 남겨 환산 확인으로 막는다(#307·#322)
    ("agri", "상토 2톤", [("S1", 2, "톤")], BLOCKED),
    ("agri", "상토 40kg", [("S1", 40, "kg")], BLOCKED),
    ("agri", "비료 40kg", [("N1", 40, "kg")], BLOCKED),
    ("agri", "상토 2 톤", [("S1", 2, "톤")], BLOCKED),
    ("agri", "비료 40 kg", [("N1", 40, "kg")], BLOCKED),
    ("agri", "상토 3빠레트", [("S1", 3, "빠레트")], BLOCKED),
    ("agri", "상토 1천개", [("S1", 1, "천개")], BLOCKED),
    ("office", "볼펜 2다스", [("B1", 2, "다스")], BLOCKED),
    ("office", "볼펜 2다스만 보내주세요", [("B1", 2, "다스")], BLOCKED),
    ("office", "볼펜 2톤주세요", [("B1", 2, "톤")], BLOCKED),
    ("office", "볼펜 6 다스", [("B1", 6, "다스")], BLOCKED),
    ("office", "복사지 2연", [("P1", 2, "연")], BLOCKED),
    ("office", "볼펜 2더즌", [("B1", 2, "더즌")], BLOCKED),
    # 때·횟수·기간은 수량이 아니다
    ("agri", "상토 3시에", [("S1", None, None)], BLOCKED),
    ("agri", "상토 두 포 반", [("S1", 2, "포 반")], BLOCKED),
    ("agri", "상토 10포반", [("S1", 10, "포반")], BLOCKED),
    ("agri", "상토 10됨", [("S1", 10, "포")], OK),
    ("agri", "상토 5포랑 무슨 약 써야 해요", [("S1", 5, "포")], OK),
    ("agri", "상토 10개월", [("S1", None, None)], BLOCKED),
    # 영문자에 붙은 숫자는 단위가 붙어 있을 때만 수량이다(#315·#321)
    ("office", "복사지 A4 보내주세요", [("P1", None, None)], BLOCKED),
    ("office", "복사지 A4 3박스", [("P1", 3, "박스")], OK),
    ("office", "복사지 B5 3박스", [("P1", 3, "박스")], OK),
    ("office", "볼펜x3", [("B1", 3, "EA")], OK),
    ("agri", "비료 20kg7포", [("N1", 7, "포")], OK),
    ("agri", "상토 50L9포", [("S1", 9, "포")], OK),
    ("agri", "상토 10포 비료 20kg3포", [("S1", 10, "포"), ("N1", 3, "포")], OK),
    ("office", "볼펜5EA USB3EA", [("B1", 5, "EA"), (None, 3, "EA")], BLOCKED),
    # 곱하기 꼴은 곱하지 않고 막는다(#321)
    ("office", "볼펜 2x15EA", [("B1", 2, "x15EA")], BLOCKED),
    ("office", "볼펜 2x15", [("B1", None, None)], BLOCKED),
    ("agri", "상토 2x15포", [("S1", 2, "x15포")], BLOCKED),
    # 마지막 수량 뒤에 남은 품목은 빈 수량 줄(#321)
    ("agri", "상토 15포 비료 2.5", [("S1", 15, "포"), ("N1", None, None)], BLOCKED),
    ("agri", "상토 10포 비료", [("S1", 10, "포"), ("N1", None, None)], BLOCKED),
    (
        "office",
        "볼펜 21EA 복사지 A4 보내주세요",
        [("B1", 21, "EA"), ("P1", None, None)],
        BLOCKED,
    ),
    ("office", "볼펜 22EA 복사지 보내주세요", [("B1", 22, "EA"), ("P1", None, None)], BLOCKED),
    ("agri", "상토 10포 상토로 부탁해요", [("S1", 10, "포")], OK),
    ("agri", "10포 상토", [("S1", 10, "포")], OK),
    # 그대로여야 하는 것
    ("agri", "들찬 복합비료 21-17-17 3포", [("F1", 3, "포")], OK),
    ("office", "복사지 A4 80g 3박스", [("P1", 3, "박스")], OK),
    ("office", "생수 500ml 20병", [("W1", 20, "병")], OK),
    ("office", "볼펜 1,000EA", [("B1", 1000, "EA")], OK),
    ("office", "12,500개", [(None, 12500, "개")], BLOCKED),
    # 나눠 보내거나 층·곳별로 되풀이하는 주문은 수량을 비워 막는다(#330)
    ("agri", "고토 10포씩 2번 보내주세요", [("G1", None, None)], BLOCKED),
    ("agri", "고토 5포씩 3개월", [("G1", None, None)], BLOCKED),
    ("agri", "상토 10포 매주 3번", [("S1", None, None)], BLOCKED),
    ("office", "생수 20병씩 4번", [("W1", None, None)], BLOCKED),
    ("office", "복사지 3박스씩 2층 3층 4층에", [("P1", None, None)], BLOCKED),
    ("office", "복사지 3박스 2층씩", [("P1", None, None)], BLOCKED),
    ("agri", "상토 10포씩 두 번", [("S1", None, None)], BLOCKED),
    ("agri", "상토 10포씩, 3개월", [("S1", None, None)], BLOCKED),
    ("office", "생수 20병 3일마다", [("W1", None, None)], BLOCKED),
    ("agri", "상토 10포씩 보내주세요", [("S1", 10, "포")], OK),
    ("office", "볼펜 10EA 302호", [("B1", 10, "EA")], OK),
    ("agri", "오후 3시 상토 10포", [("S1", 10, "포")], OK),
    ("agri", "상토 10포 3만원", [("S1", 10, "포")], OK),
    # 띄어 쓴 말도 붙여 쓴 말처럼 가른다(#331)
    ("agri", "고토 3 빠레트", [("G1", 3, "빠레트")], BLOCKED),
    ("office", "복사지 2 연", [("P1", 2, "연")], BLOCKED),
    ("office", "볼펜 8 타스", [("B1", 8, "타스")], BLOCKED),
    ("office", "볼펜 10 dozen", [("B1", 10, "dozen")], BLOCKED),
    ("agri", "고토 1만 포", [("G1", 1, "만 포")], BLOCKED),
    ("agri", "고토 1만포", [("G1", 1, "만포")], BLOCKED),
    ("office", "볼펜 1만 EA", [("B1", 1, "만 EA")], BLOCKED),
    ("office", "볼펜 10 감사합니다", [("B1", 10, "EA")], OK),
    ("office", "볼펜 10 급해요", [("B1", 10, "EA")], OK),
    ("office", "볼펜 10 정도 주세요", [("B1", 10, "EA")], OK),
    ("office", "볼펜 10 택배로 배송해주세요", [("B1", 10, "EA")], OK),
    ("office", "볼펜 10 주말 전에 부탁", [("B1", 10, "EA")], OK),
    ("office", "복사지 3 A4", [("P1", 3, "박스")], OK),
    ("agri", "상토 10 및 말뚝 5", [("S1", 10, "포"), ("K1", 5, "개")], OK),
    ("agri", "상토 10개만요", [("S1", 10, "개")], BLOCKED),
    ("agri", "상토 2만 더", [("S1", 2, "포")], OK),
    ("agri", "상토 5만 원", [("S1", None, None)], BLOCKED),
    ("office", "볼펜 0.7 검정 10EA", [("B1", 10, "EA")], OK),
    # 버린 숫자+셈 말은 주소·시각·금액·날짜가 아니면 막는다(#340)
    ("agri", "상토 10포씩 보내주세요\n매주 2번", [("S1", None, None)], BLOCKED),
    ("agri", "상토 10포 주 3번", [("S1", None, None)], BLOCKED),
    ("agri", "고토 10포 월 2번", [("G1", None, None)], BLOCKED),
    ("agri", "고토 10포 격주로 2번", [("G1", None, None)], BLOCKED),
    ("agri", "상토 10포 3일 간격으로 2번", [("S1", None, None)], BLOCKED),
    ("office", "생수 20병씩 2시 4시", [("W1", None, None)], BLOCKED),
    ("office", "생수 20병씩 2시에 4시에", [("W1", None, None)], BLOCKED),
    ("agri", "상토 10포 2번 보내주세요", [("S1", None, None)], BLOCKED),
    ("agri", "상토 10포 두 번 보내주세요", [("S1", None, None)], BLOCKED),
    ("agri", "상토 10포\n3개월", [("S1", None, None)], BLOCKED),
    ("office", "볼펜 10EA 302호\n2번", [("B1", None, None)], BLOCKED),
    ("office", "볼펜 10EA, 오후 3시까지", [("B1", 10, "EA")], OK),
    ("office", "볼펜 10EA 12월 20일까지", [("B1", 10, "EA")], OK),
    ("office", "볼펜 10EA 12월 20일에", [("B1", 10, "EA")], OK),
    ("office", "볼펜 10EA 20일 오전에", [("B1", 10, "EA")], OK),
    ("office", "볼펜 10EA 3시 30분에 배송", [("B1", 10, "EA")], OK),
    ("office", "볼펜 10EA 3만원 2층 302호", [("B1", 10, "EA")], OK),
    ("office", "볼펜 10EA 1,000원 2026년", [("B1", 10, "EA")], OK),
    ("office", "볼펜 10EA 10월분", [("B1", 10, "EA")], OK),
    ("office", "볼펜 10EA 두 번째 창고", [("B1", 10, "EA")], OK),
    ("office", "볼펜 10EA 한번 확인해 주세요", [("B1", 10, "EA")], OK),
    # 되풀이 말이 있는 건은 어느 줄의 날짜·시각·층·호든, 없어도 같은 꼴이 둘이면 막는다(#345)
    ("agri", "고토 10포씩\n2층 3층", [("G1", None, None)], BLOCKED),
    ("office", "복사지 3박스씩 2층 3층에", [("P1", None, None)], BLOCKED),
    # 두 날짜·요일은 수량을 비우지 않고 배송일 물음이 막는다(#303, test_dates)
    ("agri", "상토 10포 5일, 12일", [("S1", 10, "포")], OK),
    ("agri", "상토 21포씩 보내주세요\n15일에\n25일에", [("S1", None, None)], BLOCKED),
    ("agri", "상토 23포씩 오전 10시, 오후 2시까지", [("S1", None, None)], BLOCKED),
    ("agri", "상토 24포 매일 3시에", [("S1", None, None)], BLOCKED),
    ("agri", "상토 26포 매주 월요일 10시에", [("S1", None, None)], BLOCKED),
    ("agri", "상토 10포씩 보내주세요\n302호", [("S1", None, None)], BLOCKED),
    ("agri", "상토 10포 매주 화요일", [("S1", None, None)], BLOCKED),
    ("office", "볼펜 10EA 301호, 302호", [("B1", 10, "EA")], BLOCKED),
    ("office", "볼펜 10EA 2층, 3층", [("B1", 10, "EA")], BLOCKED),
    ("agri", "상토 10포 화요일 목요일에", [("S1", 10, "포")], OK),
    ("office", "볼펜 10EA 12월 20일까지, 27일까지", [("B1", 10, "EA")], OK),
    ("office", "볼펜 10EA 301호 2층", [("B1", 10, "EA")], OK),
    ("agri", "상토 10포 24일 10시", [("S1", 10, "포")], OK),
    ("agri", "상토 10포 12월 20일까지", [("S1", 10, "포")], OK),
    ("agri", "상토 10포 오후 3시까지", [("S1", 10, "포")], OK),
    ("agri", "상토 10포 5일에, 비료 5포 5일에", [("S1", 10, "포"), ("N1", 5, "포")], OK),
    # 호·층 앞의 쉼표는 천 단위가 아니라 늘어놓기다(#348)
    ("office", "볼펜 10EA 301,302호", [("B1", 10, "EA")], BLOCKED),
    ("office", "볼펜 10EA 301,302호로 보내주세요", [("B1", 10, "EA")], BLOCKED),
    ("agri", "상토 10포 301,302호", [("S1", 10, "포")], BLOCKED),
    ("agri", "상토 10포 301호,302호", [("S1", 10, "포")], BLOCKED),
    ("agri", "상토 10포 101,102,103호에", [("S1", 10, "포")], BLOCKED),
    ("agri", "상토 10포 2,3층", [("S1", 10, "포")], BLOCKED),  # 2 는 층 번호다
    ("office", "볼펜 1,000EA 302호", [("B1", 1000, "EA")], OK),
    # 곳은 토막마다 하나, 이름은 앞 낱말까지다 — 둘 이상이면 막는다(#350)
    ("agri", "상토 13포 B101,B102호로", ANY, BLOCKED),
    ("agri", "상토 14포 B1,B2층으로", ANY, BLOCKED),
    ("agri", "상토 10포 301.302호로", ANY, BLOCKED),
    ("agri", "상토 10포 1.2층", ANY, BLOCKED),
    ("agri", "상토 10포 2.3.4층", ANY, BLOCKED),
    ("agri", "상토 10포 본관 3층, 별관 3층", ANY, BLOCKED),
    ("agri", "상토 10포 지하 1층, 1층", ANY, BLOCKED),
    ("agri", "상토 10포 B1층, 1층", ANY, BLOCKED),
    ("agri", "상토 10포 가동 301호, 나동 301호", ANY, BLOCKED),
    ("agri", "상토 10포 본관3,별관3층", ANY, BLOCKED),
    ("agri", "상토 10포 지하,1층", ANY, BLOCKED),
    ("agri", "상토 10포 지하 및 1층", ANY, BLOCKED),
    ("agri", "상토 10포 1, 지하 1층", ANY, BLOCKED),
    ("agri", "상토 10포 301-302호", ANY, BLOCKED),
    ("agri", "상토 10포 B1 1층", ANY, BLOCKED),
    ("agri", "상토 0.5포 302호", [("S1", 0.5, "포")], OK),
    ("agri", "상토 10포 지하 1층", [("S1", 10, "포")], OK),
    ("agri", "상토 1.5포 2층", [("S1", 1.5, "포")], OK),
    ("office", "볼펜 10EA 본관 3층", [("B1", 10, "EA")], OK),
    ("office", "볼펜 10EA 3층으로 보내주세요. 3층 사무실이에요", [("B1", 10, "EA")], OK),
    ("office", "볼펜 10EA 지하1층, 지하 1층", [("B1", 10, "EA")], OK),
    ("agri", "상토 3층에 10포, 비료 3층에 5포", [("S1", 10, "포"), ("N1", 5, "포")], OK),
    # 두 층·호 사이에 낱말만 있거나 이름 둘을 이어 놓으면 두 곳이다(#352)
    ("agri", "상토 10포 본관, 별관 3층으로", ANY, BLOCKED),
    ("agri", "상토 10포 A동, B동 302호로", ANY, BLOCKED),
    ("agri", "상토 10포 본관이랑 별관 3층", ANY, BLOCKED),
    ("agri", "상토 10포 본관(3층), 별관(3층)", ANY, BLOCKED),
    ("agri", "상토 10포 본관: 3층, 별관: 3층", ANY, BLOCKED),
    ("agri", "상토 10포 본관-3층, 별관-3층", ANY, BLOCKED),
    ("agri", "상토 10포 3층 회의실, 3층 휴게실", ANY, BLOCKED),
    ("agri", "상토 10포 302호 A동, 302호 B동", ANY, BLOCKED),
    ("agri", "상토 10포 본관 사무실 3층, 별관 사무실 3층", ANY, BLOCKED),
    ("agri", "상토 10포\n본관\n3층\n별관\n3층", ANY, BLOCKED),
    ("agri", "상토 10포 301, 302호", ANY, BLOCKED),
    ("agri", "상토 301,302호 10포", ANY, BLOCKED),
    ("agri", "상토 301, 302호", ANY, BLOCKED),
    ("agri", "상토 2, 3층", ANY, BLOCKED),
    ("agri", "상토 9, 10층", ANY, BLOCKED),
    # 곳마다 제 수량이 있으면 나눠 가질 수량이 없다(#357)
    ("agri", "본관 3층에 상토 10포\n별관 3층에 비료 5포", [("S1", 10, "포"), ("N1", 5, "포")], OK),
    # 품목 뒤의 단위 없는 수는 수량이지 곳 토막이 아니다(#352)
    ("agri", "상토 10\n3층으로 보내주세요", [("S1", 10, "포")], OK),
    ("agri", "상토 5\n3층으로 보내주세요", [("S1", 5, "포")], OK),
    ("agri", "상토 10\n비료 5\n302호로", [("S1", 10, "포"), ("N1", 5, "포")], OK),
    ("agri", "상토 10, 302호로", [("S1", 10, "포")], OK),
    ("agri", "상토 10 302호", [("S1", 10, "포")], OK),
    ("office", "볼펜 1,000 호치키스 5개", [("B1", 1000, "EA"), ("H1", 5, "개")], OK),
    ("agri", "본관 3층 상토 10, 본관 3층 비료 5", [("S1", 10, "포"), ("N1", 5, "포")], OK),
    ("agri", "상토 10포 안녕하세요, 사무실 3층", [("S1", 10, "포")], OK),
    ("agri", "상토 10포 내일, 본관 3층", [("S1", 10, "포")], OK),
    ("agri", "상토 10포 본관, 3층 302호", [("S1", 10, "포")], OK),
    ("agri", "상토 열 포, 주소는 302호", [("S1", 10, "포")], OK),
    # 쉼표로 수에 붙은 첫 호는 수량이 아니다(#355)
    ("agri", "상토 10,301, 302호로 보내주세요", ANY, BLOCKED),
    ("agri", "상토 20,301·302호로", ANY, BLOCKED),
    ("agri", "상토 10,301 302호", ANY, BLOCKED),
    ("agri", "상토 10,301/302호", ANY, BLOCKED),
    ("agri", "상토 10,301~303호", ANY, BLOCKED),
    ("agri", "상토 10,301이랑 302호", ANY, BLOCKED),
    ("agri", "상토 5,101/102호로", ANY, BLOCKED),
    ("agri", "상토 10,301, 401호", ANY, BLOCKED),
    ("agri", "상토 10,301, 1203호", ANY, BLOCKED),
    ("agri", "상토 1,301\n302호", ANY, BLOCKED),
    # 단위 없는 쉼표 수의 끝 토막이 둥글지 않으면 뒤를 보지 않고 막는다(#360)
    ("agri", "상토 10,301, 별관 302호로 보내주세요", ANY, BLOCKED),
    ("agri", "상토 10,301 A동 302호", ANY, BLOCKED),
    ("agri", "상토 10,301\n302호", ANY, BLOCKED),
    ("agri", "상토 10,301 그리고 별관 302호", ANY, BLOCKED),
    ("agri", "상토 10,301", ANY, BLOCKED),
    ("agri", "상토 1,500, 302호로", [("S1", 1500, "포")], OK),
    ("agri", "상토 10,301포", [("S1", 10301, "포")], OK),
    # 해석기가 아는 단위를 적은 쉼표 수는 단위 없는 수가 아니다(#364)
    ("office", "볼펜 1,250자루", [("B1", 1250, "자루")], BLOCKED),
    (
        "office",
        "볼펜 1,250자루\n복사지 10박스",
        [("B1", 1250, "자루"), ("P1", 10, "박스")],
        BLOCKED,
    ),
    ("office", "복사지 1,250권", [("P1", 1250, "권")], BLOCKED),
    ("agri", "상토 1,250kg", [("S1", 1250, "kg")], BLOCKED),
    ("agri", "상토 1,250 KG", [("S1", 1250, "KG")], BLOCKED),
    ("office", "볼펜 1,250다스", [("B1", 1250, "다스")], BLOCKED),
    ("office", "볼펜 1,250세트", [("B1", 1250, "세트")], BLOCKED),
    ("office", "볼펜 1,250pcs", [("B1", 1250, "pcs")], BLOCKED),
    ("office", "볼펜 1,250개", [("B1", 1250, "개")], BLOCKED),
    ("office", "볼펜 1,200자루", [("B1", 1200, "자루")], BLOCKED),
    ("office", "생수 1,250병", [("W1", 1250, "병")], OK),
    ("agri", "상토 1,250포 반", [("S1", 1250, "포 반")], BLOCKED),
    ("agri", "상토 10,301 그리고 302호", [("S1", None, None)], BLOCKED),
    ("agri", "상토 10,301 M동 302호", [("S1", None, None)], BLOCKED),
    ("office", "볼펜 1,000 302호", [("B1", 1000, "EA")], OK),
    ("agri", "상토 1,500 302호", [("S1", 1500, "포")], OK),
    ("agri", "상토 1,000, 302호로", [("S1", 1000, "포")], OK),
    ("agri", "상토 1,250 3층", ANY, BLOCKED),
    # 이음말 뒤의 품목 이름은 앞 수량의 것이 아니다 — 모르는 품목이 남의 이름을 빌리지 않는다
    ("agri", "퇴비 2포하고 고토 5포", [(None, 2, "포"), ("G1", 5, "포")], BLOCKED),
    ("agri", "퇴비 2포와 고토 5포", [(None, 2, "포"), ("G1", 5, "포")], BLOCKED),
    ("agri", "고토 2포랑 상토 5포", [("G1", 2, "포"), ("S1", 5, "포")], OK),
]


@pytest.mark.parametrize(("who", "text", "expected", "blocked"), CASES, ids=[c[1] for c in CASES])
def test_order_text(who: str, text: str, expected: list[tuple[object, ...]], blocked: bool) -> None:
    ref = P.reference_from_dict({"products": PRICE_LISTS[who], "vague": VAGUE})
    got = P.read(ref, text, "2026-12-12")
    found = [(x.code, x.qty, x.unit if x.qty is not None else None) for x in got.lines]
    assert expected == ANY or found == expected
    asked = any(a.kind == "places" for a in got.asks)  # 곳마다인지 고르기 전에는 막힌다(#357)
    assert blocked == (
        asked or any(not x.code or x.qty is None or P.unit_issue(ref, x, x.code) for x in got.lines)
    )


# 곳 둘을 나눔표로 이은 꼴의 곱 — 기능 전 해석기가 막던 글이다(#350)
_BETWEEN = [*",.·ㆍ/ ~-+&、，:;|", ", ", ". "]
_BETWEEN += ["랑 ", "하고 ", " 및 ", "과 ", "와 ", " 그리고 ", " 또 "]
_PLACE_PAIRS = [("301", "302", "호"), ("1", "2", "층"), ("B101", "B102", "호"), ("B1", "B2", "층")]
_PLACE_PAIRS += [("B1", "1", "층"), ("1", "B1", "층"), ("지하1", "1", "층"), ("지하", "1", "층")]
_PLACE_PAIRS += [("A101", "B101", "호"), ("본관3", "별관3", "층"), ("B-101", "B-102", "호")]
_PLACE_PAIRS += [("101-301", "101-302", "호"), ("1층", "2", "층"), ("301호", "302", "호")]


@pytest.mark.parametrize(("first", "second", "unit"), _PLACE_PAIRS)
def test_two_joined_places_are_blocked(first: str, second: str, unit: str) -> None:
    ref = P.reference_from_dict({"products": PRICE_LISTS["agri"]})
    passed = []
    for sep in _BETWEEN:
        if first == "지하" and sep == " ":
            continue  # 「지하 1층」은 한 곳이다
        place = f"{first}{sep}{second}{unit}"
        for text in (f"상토 10포 {place}", f"상토 10포 {place}로 보내주세요", f"{place} 상토 10포"):
            lines = P.build_lines(ref, text)
            read = all(line.code and line.qty is not None for line in lines)
            if read and len(P.places(ref, text)) < 2:
                passed.append(text)
    assert passed == []


@pytest.mark.parametrize("text", ["A4", "B5 용지", "M10 볼트"])
def test_digit_after_latin_letter_is_not_a_quantity(text: str) -> None:
    assert P.find_qtys(text) == []


@pytest.mark.parametrize("ask", ["해주세요", " 주세요", "줘", " 부탁드려요"])
def test_request_words_do_not_name_the_next_item(ask: str) -> None:
    ref = P.reference_from_dict({"products": PRICE_LISTS["agri"]})
    assert [line.item for line in P.build_lines(ref, f"상토 10{ask} 비료 5포")] == ["상토", "비료"]


def test_change_with_a_dropped_count_leaves_the_quantity_empty() -> None:
    ref = P.reference_from_dict({"products": PRICE_LISTS["agri"]})
    draft = P.parse(ref, "상토 10포 말고 20포 주 2번으로 바꿔주세요")
    assert (draft.kind, draft.lines[0].qty) == ("change", None)


def test_part_of_a_long_item_name_does_not_borrow_the_next_item() -> None:
    ref = P.reference_from_dict(
        {
            "products": [
                {"code": "F1", "name": "들찬 복합비료 21-17-17", "unit": "포"},
                {"code": "L1", "name": "석회고토", "unit": "포"},
            ]
        }
    )
    lines = P.build_lines(ref, "복합비료 2포랑 석회고토 5포")
    assert [(line.code, line.qty) for line in lines] == [(None, 2), ("L1", 5)]


@pytest.mark.parametrize("remembered", ["포 반", "포반"])
def test_half_is_added_not_multiplied_so_it_is_not_remembered(remembered: str) -> None:
    ref = P.reference_from_dict(
        {"products": PRICE_LISTS["agri"], "customers": [{"code": "C1", "name": "가나상회"}]}
    )

    def parse(text: str, memory: dict[str, P.UnitMemo]) -> P.Draft:
        return P.parse(ref, text, sender="가나상회", at="2026-04-25 09:00", unit_memory=memory)

    # 사람이 「두 포 반」을 2.5포로 정해 확인해도 배수로 남지 않는다(#329)
    first = parse("고토 두 포 반", {})
    first.lines[0].qty, first.lines[0].unit = 2.5, "포"
    state = P.confirm(ref, first, P.State(ledger=[])).state
    assert state.unit_memory == {}

    # 이미 저장돼 있던 기억도 쓰지 않는다
    old = {P.unit_key("C1", "G1", remembered): P.UnitMemo("포", 1.25)}
    for text in ("고토 10포 반", "고토 10포반"):
        for memory in (state.unit_memory, old):
            (line,) = parse(text, memory).lines
            assert P.unit_issue(ref, line, line.code), (text, line.qty, line.unit)


def test_a_remembered_unit_fills_a_comma_quantity() -> None:
    ref = P.reference_from_dict(
        {"products": PRICE_LISTS["office"], "customers": [{"code": "C1", "name": "가나상회"}]}
    )

    def parse(memory: dict[str, P.UnitMemo]) -> P.Draft:
        return P.parse(
            ref, "볼펜 1,250자루", sender="가나상회", at="2026-04-25 09:00", unit_memory=memory
        )

    first = parse({})
    first.lines[0].qty, first.lines[0].unit = 1250, "EA"  # 사람이 「자루 = EA」로 정한다
    learned = P.confirm(ref, first, P.State(ledger=[])).state.unit_memory
    line = parse(learned).lines[0]
    assert (line.qty, line.unit) == (1250, "EA")


# 띄어 쓴 한글 수는 한 수다. 앞자리를 잃지 않는다(#335 리뷰)
@pytest.mark.parametrize(
    ("who", "words", "qty"),
    [
        ("agri", "상토 열 두 포", 12),
        ("agri", "상토 열 두포", 12),
        ("agri", "상토 열 세포", 13),
        ("agri", "상토 열 다섯 포", 15),
        ("agri", "상토 스물 다섯 포", 25),
        ("agri", "상토 서른 한 포", 31),
        ("agri", "상토 이십 오포", 25),
        ("agri", "상토 이십 오 포", 25),
        ("agri", "상토 백 오십 포", 150),
        ("agri", "상토 천 이백 오십 포", 1250),
        ("office", "복사지 열 두 박스", 12),
        ("office", "복사지 스물 네 박스", 24),
        ("agri", "상토 열 포", 10),
        ("agri", "상토 한 열 포", 10),  # 「한」은 「쯤」이다
    ],
)
def test_a_spaced_korean_number_is_one_number(who: str, words: str, qty: int) -> None:
    ref = P.reference_from_dict({"products": PRICE_LISTS[who], "vague": VAGUE})
    assert [line.qty for line in P.build_lines(ref, words)] == [qty]


# 「두 세 포」처럼 어림하는 말은 한 수로 만들지 않는다
@pytest.mark.parametrize(
    "words",
    ["두 세 포", "한 두 포", "세 네 포", "네 다섯 포", "이 삼 포", "삼 사 포", "열 한 두 포"],
)
def test_an_estimate_is_not_a_quantity(words: str) -> None:
    ref = P.reference_from_dict({"products": PRICE_LISTS["agri"], "vague": VAGUE})
    assert [(line.code, line.qty) for line in P.build_lines(ref, f"상토 {words}")] == [("S1", None)]


# 길 번호·지번의 번호는 수량이 아니다(#335 리뷰)
@pytest.mark.parametrize(
    ("who", "words", "qtys"),
    [
        ("office", "복사지 세종대로 110으로 보내주세요", [None]),
        ("agri", "상토 은행로 37, 2층", [None]),
        ("office", "복사지 필요합니다 주소 중앙로 12 3층", [None]),
        ("agri", "상토 청송리 123", [None]),
        ("agri", "상토 청송리 123-4", [None]),
        ("agri", "고토 5포 솔내리 산 12", [5]),
        ("agri", "상토 10포 솔내읍 중앙로 123", [10]),
        ("agri", "상토 10포 보내주세요 주소는 은행로 37 2층입니다", [10]),
        ("agri", "석회고토 11포 보내주세요. 주소는 가람면 가람길 12-3 입니다", [11]),
        ("agri", "상토 10포 고토 5포 은행로12길 37", [10, 5]),
        ("agri", "상토 10포요\n주소 솔내읍 청송리 123-4", [10]),
        ("office", "복사지 3박스\n세종대로 110번길 5", [3]),
        # 길 이름이 아닌 말 뒤의 수는 그대로 수량이다
        ("agri", "상토 추가로 10", [10]),
        ("agri", "상토 바로 10", [10]),
        ("agri", "상토 하우스로 10", [10]),
        ("agri", "상토로 10", [10]),
        ("office", "복사지 탕비실로 10", [10]),
        ("agri", "상토 은행로 10포", [10]),
    ],
)
def test_a_street_or_lot_number_is_not_a_quantity(
    who: str, words: str, qtys: list[int | None]
) -> None:
    ref = P.reference_from_dict({"products": PRICE_LISTS[who], "vague": VAGUE})
    assert [line.qty for line in P.build_lines(ref, words)] == qtys
