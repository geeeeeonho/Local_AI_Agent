"""텍스트 파일 인코딩 자동 판별.

게임 추출 파일은 UTF-8이 아닌 경우가 많다(일본 게임 Shift-JIS/EUC-JP, 중국 GBK/Big5, 한국 CP949,
UTF-16 BOM 없음). 레거시 인코딩은 대부분 아무 바이트열이나 "해독"은 되므로, 해독 성공 여부가 아니라
그 언어에서 실제로 자주 쓰는 글자(상용 한자·가나·한글 음절)의 비율로 가장 그럴듯한 것을 고른다.
"""
from __future__ import annotations

import unicodedata

LEGACY = ('cp949', 'cp932', 'euc_jp', 'gb18030', 'big5', 'cp1252')
# 레거시 원본은 번역 언어 글자를 담을 수 없는 경우가 많아 결과는 UTF-8로 쓴다.
UTF8 = 'utf-8'
MIN_SCORE = .9


def _encodes_as(char: str, codec: str, lead: tuple[int, int]) -> bool:
    """char가 codec에서 2바이트이고 첫 바이트가 lead 범위(상용 글자 구역)인지."""
    try:
        data = char.encode(codec)
    except UnicodeEncodeError:
        return False
    return len(data) == 2 and lead[0] <= data[0] <= lead[1]


def _punctuation(char: str) -> bool:
    return unicodedata.category(char)[0] in 'PSZN' or '　' <= char <= '〿' or '！' <= char <= '～'


def _korean(char):
    # KS X 1001 상용 음절(EUC-KR 2바이트로 인코딩되는 음절). 낱자모(ㄱ·ㅋ)는 _score에서 따로 센다.
    return '가' <= char <= '힣' and _encodes_as(char, 'euc_kr', (0xb0, 0xc8))


def _japanese(char):
    # 전각 가나와 JIS 제1수준 한자(Shift-JIS 첫 바이트 0x88~0x9F). 반각 가나는 다른 인코딩을 잘못 읽은
    # 흔적이라(GBK를 CP932로 읽으면 반각 가나가 쏟아진다) 상용 글자로 치지 않는다.
    return 'ぁ' <= char <= 'ヿ' or _encodes_as(char, 'cp932', (0x88, 0x9f))


def _simplified(char):
    return _encodes_as(char, 'gb2312', (0xb0, 0xd7))      # GB2312 1급 한자(상용 3755자)


def _traditional(char):
    return _encodes_as(char, 'big5', (0xa4, 0xc6))        # Big5 상용 한자 구역


def _western(char):
    return unicodedata.category(char)[0] == 'L' and ord(char) < 0x250


SCORERS = {'cp949': _korean, 'cp932': _japanese, 'euc_jp': _japanese, 'gb18030': _simplified,
           'big5': _traditional, 'cp1252': _western}


def _kana(char):
    return 'ぁ' <= char <= 'ヿ'


def _jamo(char):
    return 'ㄱ' <= char <= 'ㆎ'


def _score(text: str, codec: str) -> float:
    """해독한 글 가운데 그 언어에서 흔히 쓰는 글자의 비율(0~1)."""
    wide = [char for char in text if ord(char) > 127]
    if not wide:
        return 1.0
    sample = wide[:20000]
    # 한국어 낱자모는 'ㅋㅋ'·'ㅠㅠ'처럼 같은 글자가 이어질 때 자연스럽다. 제각각인 낱자모 줄은
    # EUC-JP 가나(같은 바이트 구역)를 CP949로 잘못 읽은 흔적이다. 전각 가나는 어느 인코딩에서도 자연스럽다.
    repeated = {i for i in range(len(sample) - 1) if _jamo(sample[i]) and sample[i] == sample[i + 1]}
    repeated |= {i + 1 for i in repeated}
    useful = sum(1 for i, char in enumerate(sample)
                 if SCORERS[codec](char) or _punctuation(char) or _kana(char) or i in repeated)
    return useful / len(sample)


def _utf16_without_bom(raw: bytes):
    """ASCII가 섞인 UTF-16(BOM 없음)은 한쪽 자리 바이트가 대부분 0이다."""
    if len(raw) < 4 or len(raw) % 2:
        return None
    even, odd = raw[0::2][:20000], raw[1::2][:20000]
    zero_even, zero_odd = even.count(0) / len(even), odd.count(0) / len(odd)
    if zero_odd >= .3 and zero_even <= .05:
        return 'utf-16-le'
    if zero_even >= .3 and zero_odd <= .05:
        return 'utf-16-be'
    return None


def decode(raw: bytes) -> tuple[str, str]:
    """(본문, 인코딩 이름). 판별할 수 없으면 ValueError."""
    if raw.startswith(b'\xef\xbb\xbf'):
        return raw[3:].decode('utf-8'), 'utf-8-sig'
    if raw.startswith((b'\xff\xfe', b'\xfe\xff')):
        try:
            return raw.decode('utf-16'), 'utf-16'
        except UnicodeDecodeError as exc:
            raise ValueError('Invalid UTF-16 text') from exc
    if b'\x00' in raw:
        codec = _utf16_without_bom(raw)
        if codec is None:
            raise ValueError('Binary file or unsupported text encoding')
        try:
            return raw.decode(codec), codec
        except UnicodeDecodeError as exc:
            raise ValueError('Invalid UTF-16 text') from exc
    try:
        return raw.decode('utf-8'), 'utf-8'
    except UnicodeDecodeError:
        pass
    best = None
    for codec in LEGACY:
        if codec == 'cp1252' and best is not None and best[0][0] >= MIN_SCORE:
            break       # 서유럽 코드 페이지는 어떤 바이트든 글자로 읽히므로 한중일 후보가 모두 안 맞을 때만
        try:
            text = raw.decode(codec)
        except UnicodeDecodeError:
            continue
        # 순위: 점수 → 같은 점수면 동점 기준(_tie) → 목록 순서(한국어 → 일본어 → 중국어 → 서유럽)
        rank = (_score(text, codec), _tie(text, codec))
        if best is None or rank > best[0]:
            best = (rank, text, codec)
    if best is None or best[0][0] < MIN_SCORE:
        raise ValueError('Cannot determine the text encoding; save the file as UTF-8 and retry')
    return best[1], best[2]


def _tie(text: str, codec: str) -> int:
    """EUC 계열(EUC-KR·EUC-JP·GB2312)은 바이트 구조가 같아 한자만 있는 글은 셋 다 그럴듯하게 읽힌다.
    일본어 문장에는 거의 항상 가나가 섞이므로, 가나 없이 읽힌 일본어 후보는 동점일 때 뒤로 미룬다.
    (가산점은 주지 않는다: 한국어의 'ㅋㅋ' 같은 낱자모가 EUC-JP에서는 가나로 읽힌다.)"""
    if codec in ('cp932', 'euc_jp'):
        return 0 if any(map(_kana, text)) else -1
    return 0


def output_encoding(encoding: str, suffix: str = '') -> str:
    """결과 파일 인코딩. UTF 계열은 원본 그대로, 레거시는 UTF-8(표 파일은 엑셀이 알아보도록 BOM 포함)."""
    if encoding in LEGACY:
        return 'utf-8-sig' if suffix.lower() in ('.csv', '.tsv') else UTF8
    return encoding
