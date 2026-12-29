"""개발 실행 진입점: `python run.py`"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from pdf_studio.collector import gather  # noqa: E402

if __name__ == "__main__":
    # 무거운 화면 부품을 불러오기 전에 우클릭 다중 선택부터 모은다(대표가 아니면 바로 끝)
    args = gather(sys.argv[1:])
    if args is None:
        raise SystemExit(0)
    from pdf_studio.main import main

    raise SystemExit(main(args))
