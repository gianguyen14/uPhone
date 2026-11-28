#!/usr/bin/env python3
"""Nạp DTB + kernel vào PongoOS 2.x (05ac:4141) rồi bootl.

load-linux cũ gửi 0x21/1 không kèm kích thước, nên PongoOS 2.x chỉ nhận tối đa 1 MiB.
Ở đây mỗi lần upload đều khai báo kích thước (4 byte). Không gọi set_configuration,
reset hay clear_halt: PongoOS không xử lý chúng và endpoint bulk có thể bị kẹt.
"""
import argparse
import lzma
import re
import struct
import sys
import time
from pathlib import Path

import usb.core

ROOT = Path(__file__).resolve().parent.parent
EP_OUT = 0x02
CHUNK = 1024 * 1024
DTB_MAX = 256 * 1024            # LINUX_DTREE_SIZE
UPLOAD_MAX = 128 * 1024 * 1024  # UPLOADSZ_MAX


def ctl(dev, req, data=None, value=0):
    return dev.ctrl_transfer(0x21, req, value, 0, data, timeout=5000)


def stdout(dev):
    try:
        return bytes(dev.ctrl_transfer(0xA1, 1, 0, 0, 0x1000, timeout=2000)).decode("utf-8", "replace")
    except usb.core.USBError:
        return ""


def command(dev, text):
    """Chạy một lệnh shell và trả về phần log mới."""
    stdout(dev)                 # bỏ log cũ
    ctl(dev, 4)                 # wValue=0: lệnh ghi stdin chờ tới khi lệnh chạy xong
    ctl(dev, 3, (text + "\n").encode())
    time.sleep(0.3)
    out = stdout(dev)
    if out:
        print(out.rstrip())
    return out


def try_ctl(dev, req, data=None):
    try:
        ctl(dev, req, data)
        return True
    except usb.core.USBError as e:
        if e.errno != 32:       # 32 = STALL: PongoOS từ chối
            raise
        return False


def sync_endpoint(dev):
    """Giải phóng upload dở dang và đồng bộ lại data toggle của EP 0x02."""
    try_ctl(dev, 1, struct.pack("<I", 512))   # STALL = đang chờ dữ liệu từ lần trước
    dev.write(EP_OUT, b"\0", timeout=3000)    # có thể bị bỏ nếu lệch toggle
    time.sleep(0.1)
    try_ctl(dev, 1)                           # mở lại nếu gói trên đã được nhận
    dev.write(EP_OUT, b"\0", timeout=3000)
    time.sleep(0.1)
    ctl(dev, 2)


def upload(dev, data, name):
    ctl(dev, 2)
    if not try_ctl(dev, 1, struct.pack("<I", len(data))):
        sys.exit(f"{name}: PongoOS từ chối upload (còn kẹt). Hãy reboot máy vào lại PongoOS.")
    # usbfs giới hạn 16 MiB mỗi lần gửi (Errno 12), nên chia khối. Khối là bội của 512
    # để PongoOS không thấy gói ngắn giữa chừng và vẫn gộp thành một upload.
    sent = 0
    for off in range(0, len(data), CHUNK):
        sent += dev.write(EP_OUT, data[off:off + CHUNK], timeout=60000)
    if sent != len(data):
        sys.exit(f"{name}: chỉ gửi được {sent}/{len(data)} byte")
    time.sleep(0.2)
    print(f"[OK] {name}: {sent} byte")


def wait_pongo(version="", seconds=30):
    """Chờ thiết bị PongoOS; nếu có version thì chờ đúng bản đó."""
    for _ in range(seconds):
        dev = usb.core.find(idVendor=0x05AC, idProduct=0x4141)
        try:
            if dev is not None and version in dev.serial_number:
                return dev
        except (usb.core.USBError, ValueError):
            pass                # đang kết nối lại
        time.sleep(1)
    return None


def chainload(path):
    """Từ PongoOS đang chạy (vd. bản của turdusra1n) chuyển sang PongoOS trong file (bootr)."""
    data = path.read_bytes()
    m = re.search(rb"pongoOS (\d+\.\d+\.\d+-[0-9a-f]+)", data)
    if not m:
        sys.exit(f"{path}: không phải ảnh PongoOS")
    want = m.group(1).decode()
    dev = wait_pongo()
    if dev is None:
        sys.exit("Không thấy 05ac:4141 (PongoOS).")
    if want in dev.serial_number:
        return dev
    sync_endpoint(dev)
    upload(dev, data, f"PongoOS {want}")
    try:
        ctl(dev, 3, b"bootr\n")
    except usb.core.USBError:
        pass                    # PongoOS cũ ngắt USB khi nhảy sang bản mới
    time.sleep(3)
    dev = wait_pongo(want)
    if dev is None:
        sys.exit(f"Không thấy PongoOS {want} sau bootr. Xem màn hình iPhone.")
    print(f"[OK] Đang chạy PongoOS {want}")
    time.sleep(2)
    return dev


def pad_kernel(data):
    """Chèn đệm để PongoOS cấp đủ bộ nhớ giải nén.

    PongoOS chỉ cấp (cỡ file upload + 256 KiB) rồi giải nén cả kernel vào đó, nên kernel
    nén nhỏ sẽ ghi tràn. Đệm số 0 sau luồng LZMA cho file upload lớn hơn image_size.
    """
    # Chỉ giải nén một luồng: lzma.decompress() sẽ coi phần đệm số 0 là vô số luồng nối tiếp.
    dec = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE)
    try:
        raw = dec.decompress(data)
    except lzma.LZMAError:
        return data             # không phải LZMA: để nguyên
    if not dec.eof:
        return data
    if raw[56:60] != b"ARM\x64":
        sys.exit("Kernel giải nén ra không phải ARM64 Image")
    need = struct.unpack("<Q", raw[16:24])[0] + 64 * 1024
    if len(data) >= need:
        return data
    if data[5:13] != b"\xff" * 8:
        # Luồng không có dấu kết thúc thì phần đệm sẽ bị giải nén như dữ liệu: nén lại.
        print("[..] Nén lại kernel có dấu kết thúc...")
        data = lzma.compress(raw, format=lzma.FORMAT_ALONE)
    return data.ljust(need, b"\0")


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("-k", "--kernel", type=Path, default=ROOT / "resources/sandcastle/linux-sandcastle/Linux.lzma",
                   help="Image.lzma hoặc Image thô (mặc định: Linux sandcastle chạy từ ramdisk)")
    p.add_argument("-d", "--dtb", type=Path, default=ROOT / "resources/sandcastle/linux-sandcastle/dtbpack",
                   help="dtbpack hoặc .dtb")
    p.add_argument("--chainload", type=Path, metavar="PONGO.bin",
                   help="chuyển sang bản PongoOS này trước (nếu đang chạy bản khác)")
    p.add_argument("--no-boot",action="store_true", help="chỉ upload, không gọi bootl")
    p.add_argument("--log", action="store_true", help="chỉ đọc log của PongoOS rồi thoát")
    a = p.parse_args()

    try:
        dev = chainload(a.chainload) if a.chainload else usb.core.find(idVendor=0x05AC, idProduct=0x4141)
    except usb.core.USBError as e:
        sys.exit("Thiếu quyền USB: chạy lại bằng sudo." if e.errno == 13 else f"Lỗi USB: {e}")
    if dev is None:
        sys.exit("Không thấy 05ac:4141 (PongoOS).")

    try:
        if a.log:
            print(stdout(dev))
            return

        dtb, kernel = a.dtb.read_bytes(), a.kernel.read_bytes()
        if dtb[:4] not in (b"Cows", b"\xd0\x0d\xfe\xed") or len(dtb) > DTB_MAX:
            sys.exit(f"{a.dtb}: không phải dtbpack/DTB hợp lệ")
        if kernel[:2] == b"\x1f\x8b" or not 0 < len(kernel) <= UPLOAD_MAX:
            sys.exit(f"{a.kernel}: PongoOS chỉ nhận LZMA hoặc Image thô, không nhận gzip")

        kernel = pad_kernel(kernel)
        sync_endpoint(dev)
        upload(dev, dtb, "DTB")
        if "please upload" in command(dev, "fdt"):
            sys.exit("PongoOS không nhận được DTB.")
        upload(dev, kernel, "Kernel")

        if a.no_boot:
            print("Đã upload xong, chưa boot (--no-boot).")
            return
    except usb.core.USBError as e:
        if e.errno == 13:
            sys.exit("Thiếu quyền USB: chạy lại bằng sudo.")
        sys.exit(f"Lỗi USB: {e}\nHãy reboot iPhone vào lại PongoOS rồi chạy lại ngay, "
                 "không chạy script nào khác trước đó.")

    print("[..] bootl")
    try:
        out = command(dev, "bootl")
        if "failed to apply overlay" in out:
            sys.exit("DTB hỏng trong RAM; reboot và thử lại.")
    except usb.core.USBError:
        pass                    # PongoOS ngắt USB khi nhảy vào kernel

    for _ in range(60):
        time.sleep(1)
        # 18d1:0000 = Linux sandcastle, 0525:a4a2 = kernel Ubuntu (g_ether)
        if any(usb.core.find(idVendor=v, idProduct=p) for v, p in ((0x18D1, 0x0000), (0x0525, 0xA4A2))):
            print("[OK] Linux đã lên (USB gadget). Đặt IP host 172.16.1.2/24, máy ở 172.16.1.1.")
            return
    print("Đã gửi bootl nhưng sau 60s chưa thấy USB gadget của Linux. Xem màn hình iPhone.")


if __name__ == "__main__":
    main()
