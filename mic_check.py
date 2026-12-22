"""Local microphone meter. No files, API keys or cloud calls."""
import socket
import time
from bridge import FRAME_BYTES, rms_pcm

if __name__ == "__main__":
    with socket.create_server(("0.0.0.0", 5000)) as server:
        print("Waiting for RED on TCP 5000. Press Ctrl+C to stop.")
        conn, _ = server.accept()
        with conn, conn.makefile("rb") as stream:
            peak = 0
            last = time.monotonic()
            while frame := stream.read(FRAME_BYTES):
                if len(frame) != FRAME_BYTES:
                    break
                peak = max(peak, rms_pcm(frame))
                if time.monotonic() - last >= 0.5:
                    print("Peak frame RMS:", peak)
                    last, peak = time.monotonic(), 0
