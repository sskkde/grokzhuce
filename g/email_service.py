"""邮箱服务类 - 适配 YYDS Mail (https://vip.215.im/docs)

整体替换原 cloudflare_temp_email 后端：
- 鉴权：API Key（X-API-Key 头，AC- 前缀）
- 创建临时邮箱：POST /v1/accounts（域名自动从公开接口 GET /v1/domains 选取）
- 获取验证码：GET /v1/messages/next?address=&wait=30（长轮询，服务端已抽取 verificationCode）
- 删除邮箱：DELETE /v1/accounts/{id}（用 temp token Bearer）

保留 create_email / fetch_verification_code / delete_email 方法签名，
grok.py 无需任何改动。
"""
import os
import re
import time
import string
import random
import requests
from dotenv import load_dotenv


def _looks_like_date(digits: str) -> bool:
    if not digits or not digits.isdigit():
        return False
    if len(digits) == 4:
        n = int(digits)
        if 1900 <= n <= 2099:
            return True
    if len(digits) == 8:
        year = int(digits[:4])
        month = int(digits[4:6])
        day = int(digits[6:8])
        if 1900 <= year <= 2099 and 1 <= month <= 12 and 1 <= day <= 31:
            return True
    return False


def _normalize_mail_text(text: str) -> str:
    """HTML 粗剥离，便于从邮件正文抽码。"""
    if not text:
        return ""
    if "<" in text and ">" in text:
        text = re.sub(r"(?is)<script[^>]*>.*?</script>", " ", text)
        text = re.sub(r"(?is)<style[^>]*>.*?</style>", " ", text)
        text = re.sub(r"(?s)<[^>]+>", " ", text)
        text = re.sub(r"&nbsp;", " ", text)
        text = re.sub(r"&amp;", "&", text)
        text = re.sub(r"&lt;", "<", text)
        text = re.sub(r"&gt;", ">", text)
    return re.sub(r"\s+", " ", text).strip()


def extract_verification_code(text: str):
    """从邮件主题/正文提取验证码。

    兼容：
    - 通用 verification code / 验证码 格式
    - xAI: 主题 `UTF-6PW xAI confirmation code`，正文 code 在 confirm 关键词前
    """
    if not text:
        return None

    raw = text.strip()
    plain = _normalize_mail_text(text)

    # xAI 主题/正文: "{CODE} xAI confirmation code"
    for candidate in (raw, plain):
        m = re.search(
            r"(?i)\b([A-Z0-9][A-Z0-9-]{3,11})\s+xAI\s+confirmation\s+code\b",
            candidate,
        )
        if m:
            return m.group(1)

    # xAI HTML: 大号加粗验证码
    m = re.search(
        r"(?is)font-weight\s*:\s*bold[^>]*>\s*([A-Za-z0-9][A-Za-z0-9-]{3,11})\s*<",
        raw,
    )
    if m and re.search(r"\d", m.group(1)):
        return m.group(1)

    # xAI 正文: 在 "code below / email address" 后找带数字的短 token（如 UTF-6PW）
    for m in re.finditer(
        r"(?i)(?:use the code below|validate your email address)(.{0,160})",
        plain,
    ):
        window = m.group(1)
        for token in re.findall(r"\b([A-Za-z0-9][A-Za-z0-9-]{3,11})\b", window):
            if not re.search(r"\d", token):
                continue
            if _looks_like_date(token.replace("-", "")):
                continue
            if token.lower() in {"address", "email", "below", "please", "thank", "create", "2026"}:
                continue
            return token

    delim = r"\s*(?:[:：]|\bis\b|是|为|です)[\s:：]*"
    cn_ja_ko_kw = r"验证码|认证码|确认码|認証コード|인증\s*코드|코드"
    en_kw = r"verification\s*code|confirm(?:ation)?\s*code|security\s*code|passcode|OTP|pin\s*code"
    all_kw = f"{cn_ja_ko_kw}|{en_kw}"

    keyword_patterns = [
        re.compile(rf"\bcode{delim}(\d{{4,12}})\b", re.I),
        re.compile(rf"(?:{all_kw}){delim}(\d{{4,12}})\b", re.I),
        re.compile(rf"\bcode{delim}([A-Za-z0-9-]{{4,12}})\b", re.I),
        re.compile(rf"(?:{all_kw}){delim}([A-Za-z0-9-]{{4,12}})\b", re.I),
    ]

    for source in (plain, raw):
        for pattern in keyword_patterns:
            match = pattern.search(source)
            if match and match.group(1) and not _looks_like_date(match.group(1).replace("-", "")):
                return match.group(1)

    standalone = re.search(r"(?:^|\s)(\d{4,12})(?:\s|$|\.|,)", plain, re.M)
    if standalone and standalone.group(1) and not _looks_like_date(standalone.group(1)):
        return standalone.group(1)

    return None


class EmailService:
    """YYDS Mail 临时邮箱服务。

    对外方法（与旧 cloudflare_temp_email 实现保持一致）：
        create_email() -> (token, address)
        fetch_verification_code(address, max_attempts=4) -> code | None
        delete_email(address) -> bool
    """

    BASE_URL_DEFAULT = "https://maliapi.215.im/v1"

    def __init__(self):
        load_dotenv()
        api_key = os.getenv("YYDSMAIL_API_KEY", "").strip()
        if not api_key:
            raise ValueError(
                "Missing: YYDSMAIL_API_KEY（在 https://vip.215.im/api-keys 创建，AC- 前缀）"
            )
        if not api_key.startswith("AC-"):
            api_key = "AC-" + api_key
        self.api_key = api_key

        base = os.getenv("YYDSMAIL_BASE_URL", "").strip().rstrip("/")
        if not base:
            self.base_url = self.BASE_URL_DEFAULT
        else:
            if not base.startswith("http"):
                base = "https://" + base
            self.base_url = base.rstrip("/")

        self._headers = {
            "X-API-Key": self.api_key,
            "Content-Type": "application/json",
        }
        self._domains = None  # 可用域名缓存
        self._mailboxes = {}  # address -> {token, id}

    # ---------------- 内部工具 ----------------

    @staticmethod
    def _random_localpart(length: int = 12) -> str:
        alphabet = string.ascii_lowercase + string.digits
        return "".join(random.choices(alphabet, k=length))

    def _temp_headers(self, token: str) -> dict:
        return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    def _fetch_domains(self):
        """GET /v1/domains（公开免鉴权）。返回可收信域名列表。"""
        try:
            res = requests.get(
                f"{self.base_url}/domains",
                headers=self._headers,
                timeout=15,
            )
            if res.status_code != 200:
                print(f"[-] 获取域名列表失败: {res.status_code} - {res.text[:120]}")
                return []
            payload = res.json() or {}
            data = payload.get("data")
            if isinstance(data, dict):  # 某些封装可能包一层
                data = data.get("domains") or data.get("items") or []
            if not isinstance(data, list):
                return []
            usable = []
            for d in data:
                if isinstance(d, str):
                    usable.append(d)
                    continue
                if not isinstance(d, dict):
                    continue
                name = d.get("domain") or d.get("name")
                if not name:
                    continue
                # 只选可收信且 MX 未被判定失效的域名
                if d.get("receivingReady") is False:
                    continue
                if d.get("isMxValid") is False:
                    continue
                dns = d.get("dnsRecords") or {}
                if dns.get("mxValid") is False:
                    continue
                usable.append(name)
            return usable
        except Exception as e:
            print(f"[-] 获取域名列表异常: {e}")
            return []

    def _pick_domain(self):
        if self._domains is None:
            self._domains = self._fetch_domains()
        if not self._domains:
            return None
        return random.choice(self._domains)

    # ---------------- 对外接口 ----------------

    def create_email(self):
        """创建临时邮箱 POST /v1/accounts。

        返回 (token, address)，与旧版 (jwt, email) 签名兼容。
        grok.py 实际只使用 address，token 仅内部保存用于取信/删除。
        """
        domain = self._pick_domain()
        if not domain:
            print("[-] 创建邮箱失败: 没有可用域名（GET /v1/domains 返回空）")
            return None, None

        local_part = self._random_localpart()
        try:
            res = requests.post(
                f"{self.base_url}/accounts",
                headers=self._headers,
                json={"localPart": local_part, "domain": domain},
                timeout=15,
            )
            if res.status_code not in (200, 201):
                print(f"[-] 创建邮箱失败: {res.status_code} - {res.text[:200]}")
                return None, None

            data = (res.json() or {}).get("data") or {}
            address = data.get("address")
            token = data.get("token")
            inbox_id = data.get("id")
            if not address or not token:
                print(f"[-] 创建邮箱失败: 响应缺少 address/token - {data}")
                return None, None

            self._mailboxes[address] = {"token": token, "id": inbox_id}
            return token, address
        except Exception as e:
            print(f"[-] 创建邮箱异常: {e}")
            return None, None

    def fetch_verification_code(self, email, max_attempts=4):
        """GET /v1/messages/next?address=&wait=30：长轮询取下一条未读并自动标记已读。

        服务端返回的 verificationCode 字段优先；缺失时用本地
        extract_verification_code 兜底。无未读时返回 204，循环重试。
        """
        box = self._mailboxes.get(email)
        if not box or not box.get("token"):
            print(f"[-] 无法获取验证码: 未找到邮箱 token ({email})")
            return None

        headers = self._temp_headers(box["token"])

        for attempt in range(max_attempts):
            try:
                res = requests.get(
                    f"{self.base_url}/messages/next",
                    params={"address": email, "wait": 30},
                    headers=headers,
                    timeout=45,  # wait 最长 30s，留余量
                )
                if res.status_code == 204:
                    # 等待窗口内没有新邮件，稍候重试
                    time.sleep(1)
                    continue
                if res.status_code == 429:
                    body = {}
                    try:
                        body = res.json() or {}
                    except Exception:
                        pass
                    if body.get("errorCode") == "quota_exhausted":
                        print(
                            f"[-] YYDS Mail 额度用尽，重置于 {body.get('resetAt','?')}，"
                            f"购买调用包或升级套餐可恢复"
                        )
                        return None
                    try:
                        retry = int(res.headers.get("Retry-After", "3"))
                    except Exception:
                        retry = 3
                    time.sleep(min(max(retry, 1), 15))
                    continue
                if res.status_code == 200:
                    payload = res.json() or {}
                    data = payload.get("data") or {}
                    msg = data.get("message") or {}
                    # 1) 服务端抽取的验证码优先
                    code = msg.get("verificationCode")
                    if code:
                        return str(code).replace("-", "")
                    # 2) 本地兜底抽取（subject / text / html）
                    for field in ("subject", "text", "html"):
                        c = extract_verification_code(msg.get(field) or "")
                        if c:
                            return c.replace("-", "")
                    combined = "\n".join(
                        str(msg.get(f) or "") for f in ("subject", "text", "html")
                    )
                    c = extract_verification_code(combined)
                    if c:
                        return c.replace("-", "")
                    # 收到邮件但没抽到码，继续等下一封
                    time.sleep(1)
                    continue
                # 其它状态码
                print(f"[-] 取信异常: {res.status_code} - {res.text[:120]}")
                time.sleep(2)
            except Exception as e:
                print(f"[-] 取信异常: {e}")
                time.sleep(2)

        return None

    def delete_email(self, address):
        """删除临时邮箱 DELETE /v1/accounts/{id}（用 temp token Bearer）。"""
        if not address:
            return False
        box = self._mailboxes.pop(address, None)
        if not box:
            return False
        inbox_id = box.get("id")
        token = box.get("token")
        if not inbox_id or not token:
            return False
        try:
            res = requests.delete(
                f"{self.base_url}/accounts/{inbox_id}",
                headers=self._temp_headers(token),
                timeout=15,
            )
            return res.status_code in (200, 204)
        except Exception:
            return False
