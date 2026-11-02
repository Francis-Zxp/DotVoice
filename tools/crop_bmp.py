"""Crop the top right of a smoke screenshot (32-bit top-down BMP) to a PNG, for looking at the
window's caption area. Usage: python tools/crop_bmp.py IN.bmp OUT.png [WIDTH HEIGHT [INSET_TOP]]
"""
from pathlib import Path
import struct
import sys
import zlib


def read_bmp(path):
    data = Path(path).read_bytes()
    offset = struct.unpack_from('<I', data, 10)[0]
    width, height = struct.unpack_from('<ii', data, 18)
    return width, abs(height), data[offset:]


def write_png(path, width, height, rows):
    def chunk(kind, payload):
        return struct.pack('>I', len(payload)) + kind + payload + struct.pack('>I', zlib.crc32(kind + payload))
    Path(path).write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
                           + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b''))


def main():
    source, target = sys.argv[1], sys.argv[2]
    crop_w = int(sys.argv[3]) if len(sys.argv) > 3 else 460
    crop_h = int(sys.argv[4]) if len(sys.argv) > 4 else 90
    inset = int(sys.argv[5]) if len(sys.argv) > 5 else 0   # a maximised window starts off screen
    width, height, pixels = read_bmp(source)
    crop_w, crop_h = min(crop_w, width), min(crop_h, height - inset)
    rows = bytearray()
    for y in range(inset, inset + crop_h):
        rows.append(0)
        start = (y * width + width - crop_w - inset) * 4
        for x in range(crop_w):
            blue, green, red = pixels[start + x * 4:start + x * 4 + 3]
            rows += bytes((red, green, blue))
    write_png(target, crop_w, crop_h, bytes(rows))
    print(f'{source}: {width}x{height} -> {target}: {crop_w}x{crop_h}')


if __name__ == '__main__':
    main()
