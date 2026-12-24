"""`.env` 에 JWT 서명 키가 없으면 난수로 덧붙인다. 값은 화면에 출력하지 않는다."""
import re
import secrets
from pathlib import Path

path = Path(__file__).resolve().parent.parent / ".env"
text = path.read_text(encoding="utf-8") if path.exists() else ""
if not re.search(r"^JWT_SECRET=.{32,}$", text, re.M):
    text = re.sub(r"^JWT_SECRET=.*\n?", "", text, flags=re.M).rstrip("\n")
    path.write_text(f"{text}\nJWT_SECRET={secrets.token_hex(32)}\n".lstrip("\n"), encoding="utf-8")
    print("JWT_SECRET 을 만들었습니다.")
if not re.search(r"^ANTHROPIC_API_KEY=\S+", text, re.M):
    print(".env 의 ANTHROPIC_API_KEY= 뒤에 Claude API 키를 넣어 주세요.")
