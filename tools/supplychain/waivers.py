"""Print the image refs whose Trivy waiver has not expired (tools/supplychain/image-waivers.txt)."""

from datetime import date
from pathlib import Path

FILE = Path(__file__).with_name("image-waivers.txt")


def active(text: str, today: date) -> list[str]:
    out = []
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        ref, expires = line.split()  # a line without an expiry date is an error
        if today <= date.fromisoformat(expires):
            out.append(ref)
    return out


if __name__ == "__main__":
    print("\n".join(active(FILE.read_text(), date.today())))
