"""Optional local RapidOCR worker. Only private JPEG crops on inherited pipes."""
import json
import struct
import sys


def main():
    from rapidocr_onnxruntime import RapidOCR
    ocr = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1,
                   det_limit_type="max", det_limit_side_len=1152)
    while head := sys.stdin.buffer.read(4):
        size, = struct.unpack("!I", head)
        if not 0 < size <= 8 << 20:
            return
        jpg = sys.stdin.buffer.read(size)
        if len(jpg) != size:
            return
        rows, _ = ocr(jpg)
        out = []
        for quad, text, score in (rows or [])[:50]:
            x, y = zip(*quad)
            out.append(dict(text=str(text)[:120], score=round(float(score), 3),
                            box=[int(min(x)), int(min(y)), int(max(x)), int(max(y))]))
        print(json.dumps(out), flush=True)


if __name__ == "__main__":
    main()
