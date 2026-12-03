"""하차 장면 녹화 (docs/V2_FINAL_DESIGN.md §5).

    motion.py   축소 흑백 프레임 차분으로 "저장할 프레임"을 고른다 (순수 로직)
    buffer.py   JPEG 프레임을 시간 창 안에서만 보관하는 RAM 버퍼
    encoder.py  JPEG 인코딩을 capture 스레드 밖에서 한다 (크기 제한 큐)
    recorder.py 위 셋을 묶는다: offer(pkt) 한 번이면 끝
    trigger.py  C의 Control 변화로 동결 시점을 정한다 (순수 로직)
    source.py   RecordingSource: 기존 카메라 소스를 감싸 녹화·동결
    dump.py     동결 구간 디스크 저장 (현장 시험 전용, 기본 OFF)
"""
