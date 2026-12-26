"""按番号系列和编号格式分流。仅凭文件名无法确认 Peach 能否命中元数据。"""

import re
import unicodedata
from dataclasses import dataclass


@dataclass(frozen=True)
class CodeMatch:
    code: str = ""
    reason: str = ""
    review: bool = False


# 普通英文单词加序号太常见。仅对已知系列放宽连接符、大小写和全角字符。
SERIES = frozenset("""
    ABP ABW ABF ABS ADN ADX AUKG ATID ATKD AVOP BBI BBAN BDA BGN BOKD
    CEMD CJOD CLA CLOT DANDY DASD DASS DLDSS DVAJ EBOD EYAN EYS FADSS
    FSDSS FSET FSVD GVG GVH HJMO HND HUNT HUNTA HUNTB HMN HODV HZGD
    IESP IPX IPZ IPZZ IPTD IPVR JBD JEBB JUFE JUL JUC JUK JUX JUQ JUR
    KATU KAWD KBI KBJ KIRD KMHRS KTRA KUSE LULU MADV MDS MDYD MEYD
    MFYD MIAA MIDE MIDV MIFD MIMK MIRD MIST MKMP MNG MOODYZ MUKD MXGS
    NHDTA NITR NTRH OAE OFJE OPPD PBD PRED PPPE PRTD RBD RCT RCTD
    ROE S2MBD SDAB SDDE SDJS SDMU SDNM SDUA SHKD SIVR SJVA SKMJ
    SNIS SNOS SONE SORA SSIS SSNI SSNO STAR STARS START STKO
    T28 TIKB TKR TRE TSDV URE VEC VENU VEMA VRTM WAAN WANZ WAAA
    WCA WFR WZEN XRW YPAA ZEX ZUKO
""".split())

NUMBERED_SERIES = frozenset("""
    200GANA 230ORE 259LUXU 261ARA 277DCV 300MIUM 326PIT 328HMDN
    345SIMM 390JAC 420STH 483SGK 498DDH 529STCV SIRO LUXU GANA MIUM
""".split())

SERIAL_PREFIXES = frozenset("""
    SHORT SELF XYZ VIDEO SHELL VIP MEDIA ASMR IWARA PMV SCENE FULL SOURCE
    IMG VID MOV DSC DCIM WIN REC SCR CLIP CAM MP4 MKV AVI HD FHD UHD RAW
    FPS AVC HEVC H264 H265 X264 X265 AV1 AAC AC3 DTS WEB DL TG TW QQ WX MMD
    SFM CG AI VR AR PART EP VOL NO NUM FILE COPY NEW OLD JAN FEB MAR APR
    MAY JUN AUG SEP OCT NOV DEC
""".split())

_SEPARATOR = r"[-_. ]*"
_END = r"(?![A-Z0-9])"
_START = r"(?<![A-Z0-9])"
_SPECIAL = re.compile(
    _START + rf"(?:FC2{_SEPARATOR}(PPV{_SEPARATOR})?([0-9]{{5,8}})"
    rf"|HEYZO{_SEPARATOR}([0-9]{{4}})"
    rf"|(CARIBPR|CARIB|1PONDO|1PON|PACO|MURAMURA|10MUSUME){_SEPARATOR}([0-9]{{6}})[-_. ]+([0-9]{{2,3}}))" + _END
)
_SERIES_CODE = re.compile(
    _START + "(" + "|".join(sorted(SERIES | NUMBERED_SERIES)) + ")"
    + _SEPARATOR + r"([0-9]{3,5})" + _END
)
_CANDIDATE = re.compile(
    _START + r"([A-Z]{2,8}[0-9]{0,2}|[0-9]{3}[A-Z]{2,6})[-_]([0-9]{3,5})(?![0-9])"
)


def identify_code(stem: str) -> CodeMatch:
    text = unicodedata.normalize("NFKC", stem).upper()
    text = re.sub(r"[‐‑‒–—−]", "-", text)
    codes = set()
    for match in _SPECIAL.finditer(text):
        ppv, fc2, heyzo, site, date, number = match.groups()
        if fc2:
            codes.add(("FC2-PPV-" if ppv else "FC2-") + fc2)
        elif heyzo:
            codes.add("HEYZO-" + heyzo)
        else:
            codes.add(f"{site}-{date}-{number}")
    for prefix, number in _SERIES_CODE.findall(text):
        if prefix in NUMBERED_SERIES or len(number) == 3:
            codes.add(f"{prefix}-{number}")
    if len(codes) > 1:
        return CodeMatch(reason="同一文件名含多个番号，待核对", review=True)
    if codes:
        code = codes.pop()
        return CodeMatch(code, f"匹配番号 {code}")

    serial = ""
    for prefix, number in _CANDIDATE.findall(text):
        if prefix in SERIAL_PREFIXES:
            serial = prefix
        else:
            return CodeMatch(reason=f"待核对编号 {prefix}-{number}，系列或位数未确认", review=True)
    if serial:
        return CodeMatch(reason=f"{serial} 属于常见流水号")
    return CodeMatch(reason="未识别到番号")


def detect_scrape_code(stem: str) -> str | None:
    return identify_code(stem).code or None
