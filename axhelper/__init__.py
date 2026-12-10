"""연결 도우미 — 고객사 PC 의 직원 로그인 세션에서 도는 사용자 단위 프로그램(Windows).

서버로 나가는 HTTPS 만 연다. Django·키트에 기대지 않는다(임베더블 Python + pywin32 로 배포).
엑셀은 `excel.ExcelPort` 뒤에 두고, 자동 시험은 `excel.FakeExcel` 로 한다.
"""

__version__ = "0.1.0"
