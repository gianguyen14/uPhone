#!/usr/bin/env bash
# Cài Ubuntu vào nvme0n1p2 qua Linux sandcastle, thay cho Android + 04-install-rootfs.sh.
#   sudo bash utils/install-ubuntu-ssh.sh           # iPhone đang ở PongoOS (hoặc đã ở sandcastle)
#   sudo bash utils/install-ubuntu-ssh.sh --image   # chỉ tạo file ảnh, không đụng tới iPhone
#   thêm --force để ghi đè khi p2 không trống (ví dụ lần ghi trước bị đứt)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TARBALL="$ROOT/resources/rootfs/rootfs.tar.gz"
IMG="$ROOT/resources/rootfs/ubuntu-ext4.img"
PART=nvme0n1p2
DEVICE_IP=172.16.1.1
HOST_IP=172.16.1.2/24

IMAGE_ONLY=0 FORCE=0
for a in "$@"; do
    case "$a" in
        --image) IMAGE_ONLY=1 ;;
        --force) FORCE=1 ;;
        *) echo "Tham số lạ: $a"; exit 1 ;;
    esac
done

die() { echo "[!] $*" >&2; exit 1; }
[[ $EUID -eq 0 ]] || die "Chạy bằng sudo."

WORK="" CTL=""
cleanup() {
    if [[ -n "$CTL" ]]; then
        ssh -o ControlPath="$CTL/s" -O exit root@$DEVICE_IP 2>/dev/null || true
        rm -rf -- "$CTL"
    fi
    if [[ -n "$WORK" ]]; then rm -rf -- "$WORK"; fi
}
trap cleanup EXIT

# ---- 1. Tạo ảnh ext4 từ rootfs.tar.gz (cùng nội dung mà script 04 sẽ chép) ----
if [[ ! -f "$IMG" ]]; then
    [[ -f "$TARBALL" ]] || die "Không thấy $TARBALL"
    WORK="$(mktemp -d "$ROOT/resources/rootfs/.build.XXXXXX")"
    mkdir "$WORK/root"
    echo "[*] Giải nén rootfs (vài phút)..."
    tar -xzpf "$TARBALL" --numeric-owner --strip-components=1 -C "$WORK/root"
    [[ -e "$WORK/root/lib/systemd/systemd" ]] || die "rootfs thiếu systemd"

    used=$(du -sxm "$WORK/root" | cut -f1)
    size=$(( (used * 5 / 4 / 1024 + 2) * 1024 ))   # MiB, dư ít nhất 25% + 1 GiB
    echo "[*] Tạo ảnh ext4 ${size} MiB (dữ liệu ${used} MiB)..."
    # Tắt hai tính năng mới mà kernel 5.4 trên iPhone không cần/không hiểu.
    mke2fs -q -t ext4 -b 4096 -L ubuntu -O '^orphan_file,^metadata_csum_seed' \
        -d "$WORK/root" "$WORK/img" "${size}M"
    mv "$WORK/img" "$IMG"
    rm -rf -- "$WORK"; WORK=""
fi
e2fsck -fn "$IMG" >/dev/null || die "Ảnh $IMG lỗi; xoá nó rồi chạy lại."
MB=$(( $(stat -c %s "$IMG") / 1048576 ))
echo "[OK] Ảnh: $IMG (${MB} MiB)"
[[ $IMAGE_ONLY -eq 1 ]] && exit 0

# ---- 2. Đưa iPhone vào sandcastle và nối mạng USB ----
find_if() {
    local n
    for n in /sys/class/net/*; do
        [[ "$(cat "$n/device/../idVendor" 2>/dev/null)" == 18d1 ]] && { basename "$n"; return 0; }
    done
    return 1
}

if ! find_if >/dev/null; then
    echo "[*] Boot Linux sandcastle từ PongoOS..."
    python3 "$ROOT/utils/pongo_linux.py"
fi
IFACE=""
for _ in $(seq 30); do IFACE="$(find_if)" && break; sleep 1; done
[[ -n "$IFACE" ]] || die "Không thấy card mạng USB của sandcastle."
sleep 3
nmcli device set "$IFACE" managed no 2>/dev/null || true
ip addr replace "$HOST_IP" dev "$IFACE"
ip link set "$IFACE" up
for _ in $(seq 60); do ping -c1 -W1 $DEVICE_IP >/dev/null 2>&1 && break; sleep 1; done

CTL="$(mktemp -d)"
# Khoá host của ramdisk có thể đổi sau mỗi lần boot; đây là cáp USB trực tiếp.
SSH=(ssh -o ControlMaster=auto -o ControlPath="$CTL/s" -o ControlPersist=900
     -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR
     root@$DEVICE_IP)
echo "[*] Đăng nhập iPhone (mật khẩu của sandcastle: xem README, chỉ hỏi một lần)"
for i in $(seq 5); do "${SSH[@]}" true && break; [[ $i -eq 5 ]] && die "Không SSH được."; sleep 3; done

# ---- 3. Kiểm tra an toàn trước khi ghi ----
[[ "$("${SSH[@]}" uname -n)" == sandcastle ]] || die "Máy ở $DEVICE_IP không phải sandcastle."
sectors="$("${SSH[@]}" cat /sys/class/block/$PART/size)" || die "Không có $PART. Chạy bước 03 trước."
(( sectors / 2048 >= MB )) || die "$PART nhỏ hơn ảnh."
"${SSH[@]}" "grep -q '^/dev/$PART ' /proc/mounts" && die "$PART đang được mount."
nonzero="$("${SSH[@]}" "dd if=/dev/$PART bs=1M count=4 2>/dev/null | tr -d '\\0' | wc -c")"
if [[ "$nonzero" -ne 0 && $FORCE -ne 1 ]]; then
    die "$PART không trống. Nếu chắc chắn muốn xoá, chạy lại với --force."
fi

echo "Sắp GHI ĐÈ /dev/$PART ($(( sectors / 2097152 )) GiB) trên iPhone. iOS (p1) không bị đụng tới."
read -rp "Gõ GHI để tiếp tục: " ans
[[ "$ans" == GHI ]] || die "Đã huỷ."

# ---- 4. Ghi và đối chiếu ----
echo "[*] Đang ghi ${MB} MiB, đừng rút cáp..."
dd if="$IMG" bs=4M status=progress | gzip -1 | "${SSH[@]}" "gunzip -c | dd of=/dev/$PART bs=1M 2>/dev/null && sync"
echo "[*] Đối chiếu lại dữ liệu trên iPhone..."
want="$(sha256sum "$IMG" | cut -d' ' -f1)"
got="$("${SSH[@]}" "echo 3 > /proc/sys/vm/drop_caches; dd if=/dev/$PART bs=1M count=$MB 2>/dev/null | sha256sum" | cut -d' ' -f1)"
[[ "$want" == "$got" ]] || die "Dữ liệu không khớp. Chạy lại với --force."
"${SSH[@]}" "mkdir -p /mnt/p2 && mount -t ext4 -o ro /dev/$PART /mnt/p2 && test -e /mnt/p2/lib/systemd/systemd; r=\$?; umount /mnt/p2; exit \$r" \
    || die "Ghi khớp nhưng kernel không mount được ext4."

cat <<EOF
[OK] Đã cài xong Ubuntu vào $PART.
Tiếp theo: khởi động lại iPhone, vào PongoOS, rồi chạy
  sudo python3 $ROOT/utils/pongo_linux.py -k $ROOT/resources/ios/Image.lzma -d $ROOT/resources/ios/dtbpack
Khi vào được Ubuntu, chạy một lần để dùng hết phân vùng:
  sudo resize2fs /dev/$PART
EOF
