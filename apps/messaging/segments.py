"""How many text message segments a text takes (backend.md section 9).

GSM-7, where the extension characters count twice: one segment of 160, else 153 each. Anything
else is sent as UCS-2: one segment of 70 units, else 67 each. A character of two units is never
split between two segments.
"""

GSM7 = frozenset(
    "@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?"
    "¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà"
)
GSM7_EXTENDED = frozenset("\f^{}\\[~]|€")


def encoding(text):
    return "GSM-7" if all(c in GSM7 or c in GSM7_EXTENDED for c in text) else "UCS-2"


def segments(text):
    if encoding(text) == "GSM-7":
        sizes = [2 if c in GSM7_EXTENDED else 1 for c in text]
        single, part = 160, 153
    else:
        sizes = [len(c.encode("utf-16-le")) // 2 for c in text]
        single, part = 70, 67
    if sum(sizes) <= single:
        return 1 if text else 0
    count, used = 1, 0
    for size in sizes:
        if used + size > part:
            count, used = count + 1, 0
        used += size
    return count
