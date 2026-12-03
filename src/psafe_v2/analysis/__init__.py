"""동결 구간 분석 (docs/V2_FINAL_DESIGN.md §5).

    select.py   전처리: 동결 구간에서 분석할 프레임을 고른다 (순수 로직)
    analyze.py  선별 -> JPEG 디코딩 -> YOLO -> ROI 안 사람 수 · 최소 인원(하한) · 사람 사진
    handler.py  동결 이벤트 -> 분석 -> 로그·파일, 분석 전용 검출기 만들기
"""
