#!/usr/bin/env python3
"""Tạo kernel thử Wi-Fi: đưa địa chỉ MAC Wi-Fi vào dòng lệnh có sẵn trong kernel.

brcmfmac của Sandcastle bỏ cuộc ở lần probe đầu nếu chưa có MAC, và probe lại sau đó
làm chip biến mất hoặc panic. Có MAC ngay từ đầu thì chỉ cần một lần probe.
Kernel có CONFIG_CMDLINE_FORCE=y nên phải sửa chuỗi ngay trong file; không cần build lại.
Chỉ tạo file mới, kernel gốc giữ nguyên.

  python3 utils/wifi_kernel.py aa:bb:cc:dd:ee:ff -o ~/iphone7-boot/linux/Image-wifi.lzma

Cần làm một lần trên iPhone (root) trước khi boot kernel này. Driver đòi firmware sớm
nên phải là file thật trong rootfs, và wlan0-up không được gỡ chip đã chạy.
Ví dụ cho iPhone 7 (chip C-4355__s-C0, module kristoff, M-PRNL_V-u__m-5.9):

  cd /hostfs/usr/share/firmware/wifi/C-4355__s-C0
  mkdir -p /lib/firmware/brcm
  cp --remove-destination kristoff.trx  /lib/firmware/brcm/brcmfmac4355-pcie.bin
  cp --remove-destination kristoff.clmb /lib/firmware/brcm/brcmfmac4355-pcie.clm_blob
  cp --remove-destination kristoff.txcb /lib/firmware/brcm/brcmfmac4355-pcie.txcb
  cp --remove-destination P-kristoff_M-PRNL_V-u__m-5.9.txt "/lib/firmware/brcm/brcmfmac4355-pcie.hx,h9p.txt"
  sed -i '2a [ -e /sys/bus/pci/drivers/brcmfmac/0000:02:00.0 ] \\&\\& exit 0' /usr/local/bin/wlan0-up

Card mạng trên Ubuntu có tên wlp2s0. Không thay lệnh gỡ chip trong wlan0-up bằng
lệnh bind lại driver: lần probe thứ hai gây kernel panic.
"""
import argparse
import lzma
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DROP = (b"earlycon=hx_uart,0x20a0c0000 ", b" mitigations=off")   # lấy chỗ cho tham số mới


def patch(image, mac):
    """Trả về (image mới, số chỗ đã sửa)."""
    out, count = bytearray(image), 0
    for m in re.finditer(rb"earlycon=hx_uart,0x20a0c0000 console=tty0 root=[ -~]*", image):
        old = m.group()
        new = old
        for part in DROP:
            new = new.replace(part, b"")
        new += b" brcmfmac.nvram_mac_addr=" + mac.encode()
        if len(new) > len(old):
            sys.exit("Dòng lệnh mới dài hơn chỗ có sẵn")
        out[m.start():m.end()] = new.ljust(len(old), b"\0")
        count += 1
    return bytes(out), count


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("mac", help="MAC Wi-Fi: /usr/bin/syscfg /dev/nvme0n3 WMac x:6 (chạy trên iPhone)")
    p.add_argument("-k", "--kernel", type=Path, default=ROOT / "resources/ios/Image.lzma")
    p.add_argument("-o", "--output", type=Path, required=True)
    a = p.parse_args()

    mac = a.mac.strip().lower()
    if not re.fullmatch(r"([0-9a-f]{2}:){5}[0-9a-f]{2}", mac):
        sys.exit("MAC phải có dạng aa:bb:cc:dd:ee:ff")
    if a.output.resolve() == a.kernel.resolve():
        sys.exit("Không ghi đè kernel gốc")

    image = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE).decompress(a.kernel.read_bytes())
    new, count = patch(image, mac)
    if not count:
        sys.exit("Không tìm thấy dòng lệnh trong kernel")
    a.output.write_bytes(lzma.compress(new, format=lzma.FORMAT_ALONE))
    print(f"[OK] {a.output} (sửa {count} chỗ)")


if __name__ == "__main__":
    main()
