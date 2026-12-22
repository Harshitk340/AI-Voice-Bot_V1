"""ESP32 <-> Vapi voice bridge, 16 kHz mono signed 16-bit LE PCM.

Install: pip install requests websocket-client
Windows PowerShell:
  $env:VAPI_API_KEY = 'your_private_key'
  $env:VAPI_ASSISTANT_ID = 'your_assistant_id'
  python vapi_bridge_improved.py --debug

The ESP32 sends/receives continuous raw PCM on a TCP connection (default 5000).
A call opens after three consecutive loud 20-ms mic frames and closes on idle.
"""
from __future__ import annotations

import argparse
from array import array
import sys
import collections
import json
import os
import socket
import threading
import time
from datetime import datetime

import requests
import websocket
from dotenv import load_dotenv
load_dotenv()

SAMPLE_RATE = 16_000
FRAME_BYTES = 640               # 20 ms of 16-bit mono PCM
FRAME_SEC = FRAME_BYTES / (SAMPLE_RATE * 2)
SILENCE = bytes(FRAME_BYTES)
VAPI_URL = "https://api.vapi.ai/call"
ECHO_TAIL = 0.50
MAX_LEAD = 0.12                 # Max head start for speaker playback
PRE_ROLL_FRAMES = 12           # 240 ms of audio before detected speech
START_FRAMES = 3               # 60 ms of consecutive speech
RETRY_SEC = 10
LOG_LOCK = threading.Lock()


def log(who: str, message: str) -> None:
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S}\t{who}\t{message}\n"
    with LOG_LOCK:
        with open("conversation.txt", "a", encoding="utf-8") as fp:
            fp.write(line)


def rms_pcm(frame: bytes) -> int:
    """Little-endian PCM RMS without depending on audioop (Python 3.13+)."""
    samples = array('h')
    samples.frombytes(frame)
    if sys.byteorder != 'little':
        samples.byteswap()
    if not samples:
        return 0
    return int((sum(x*x for x in samples) / len(samples)) ** 0.5)


class ActiveCall:
    def __init__(self, ws: websocket.WebSocket, call_id: str):
        self.ws = ws
        self.call_id = call_id
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.next_play = 0.0
        self.play_until = 0.0
        self.last_assistant_voice = time.monotonic()
        self.started = time.monotonic()
        self.reader = None

    def mute_until(self) -> float:
        with self.lock:
            return self.play_until + ECHO_TAIL

    def pace_audio(self, esp: socket.socket, payload: bytes) -> None:
        # Each WS binary message is PCM; do not assume its length or RMS.
        for offset in range(0, len(payload), FRAME_BYTES):
            if self.stop.is_set():
                return
            piece = payload[offset:offset + FRAME_BYTES]
            if not piece:
                continue
            now = time.monotonic()
            duration = len(piece) / (2 * SAMPLE_RATE)
            loud = rms_pcm(piece) > 30
            with self.lock:
                self.next_play = max(self.next_play, now) + duration
                if loud:
                    self.play_until = self.next_play
                    self.last_assistant_voice = now
                ahead = self.next_play - now
            # This is the only thread writing playback bytes to the ESP32.
            esp.sendall(piece)
            if ahead > MAX_LEAD:
                self.stop.wait(ahead - MAX_LEAD)

    def close(self, reason: str) -> None:
        if self.stop.is_set():
            return
        print(f"[Vapi] Ending call: {reason}")
        try:
            self.ws.send(json.dumps({"type": "end-call"}))
        except Exception:
            pass
        self.stop.set()
        try:
            self.ws.close()
        except Exception:
            pass


def create_call(key: str, assistant_id: str) -> tuple[str, str]:
    response = requests.post(
        VAPI_URL,
        headers={"Authorization": f"Bearer {key}"},
        json={
            "assistantId": assistant_id,
            "transport": {
                "provider": "vapi.websocket",
                "audioFormat": {
                    "format": "pcm_s16le", "container": "raw",
                    "sampleRate": SAMPLE_RATE,
                },
            },
        },
        timeout=(5, 20),
    )
    response.raise_for_status()
    obj = response.json()
    url = obj["transport"]["websocketCallUrl"]
    if not url.startswith("wss://"):
        raise ValueError("Unexpected non-secure WebSocket URL")
    return url, obj.get("id", "unknown")


def show_control(raw: str) -> None:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return
    kind = data.get("type")
    if kind == "transcript" and data.get("transcriptType") == "final":
        role = data.get("role", "unknown")
        transcript = str(data.get("transcript", ""))
        print(f"[{role}] {transcript}")
        if os.getenv("SAVE_TRANSCRIPTS") == "1":
            log(role, transcript)
    elif kind in ("status-update", "hangup", "assistant.started", "end-of-call-report"):
        print(f"[Vapi] {kind}: {data.get('status') or data.get('endedReason') or ''}")


def vapi_reader(call: ActiveCall, esp: socket.socket) -> None:
    leftover = b""
    try:
        while not call.stop.is_set():
            try:
                message = call.ws.recv()
            except websocket.WebSocketTimeoutException:
                continue
            if message is None or message == "" or message == b"":
                break
            if isinstance(message, bytes):
                data = leftover + message
                count = len(data) & ~1
                leftover = data[count:]
                if count:
                    call.pace_audio(esp, data[:count])
            else:
                show_control(message)
                try:
                    item = json.loads(message)
                    if item.get("type") in ("hangup", "end-of-call-report"):
                        break
                except json.JSONDecodeError:
                    pass
    except Exception as exc:
        if not call.stop.is_set():
            print(f"[Vapi] Reader stopped: {exc}")
    finally:
        call.stop.set()
        try:
            call.ws.close()
        except Exception:
            pass


def start_call(key: str, assistant_id: str, esp: socket.socket) -> ActiveCall:
    print("[Vapi] Creating call...")
    url, call_id = create_call(key, assistant_id)
    try:
        ws = websocket.create_connection(url, timeout=15, enable_multithread=True)
        ws.settimeout(1.0)
    except Exception:
        # A REST call may already have been created: try server-side cancellation.
        try:
            requests.delete(
                f"{VAPI_URL}/{call_id}",
                headers={"Authorization": f"Bearer {key}"}, timeout=5,
            )
        except Exception:
            pass
        raise
    call = ActiveCall(ws, call_id)
    call.reader = threading.Thread(target=vapi_reader, args=(call, esp), daemon=True)
    call.reader.start()
    print(f"[Vapi] Connected: {call_id}")
    return call


def handle_esp(esp: socket.socket, args: argparse.Namespace, key: str, assistant_id: str) -> None:
    esp.settimeout(0.25)
    call = None
    aligned = bytearray()
    pre_roll = collections.deque(maxlen=PRE_ROLL_FRAMES)
    loud_count = 0
    last_voice = time.monotonic()
    retry_at = 0.0
    mute_until_after_close = 0.0
    debug_at = 0.0
    try:
        while True:
            now = time.monotonic()
            if call is not None:
                if call.stop.is_set():
                    mute_until_after_close = max(mute_until_after_close, call.mute_until())
                    call.close("remote end")
                    call = None
                elif now - max(last_voice, call.last_assistant_voice) > args.idle:
                    mute_until_after_close = max(mute_until_after_close, call.mute_until())
                    call.close("idle timeout")
                    call = None
                elif now - call.started > args.max_call:
                    mute_until_after_close = max(mute_until_after_close, call.mute_until())
                    call.close("maximum duration")
                    call = None

            try:
                data = esp.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if not data:
                break
            aligned.extend(data)
            # Reframe the TCP byte stream into fixed 20-ms samples.
            while len(aligned) >= FRAME_BYTES:
                frame = bytes(aligned[:FRAME_BYTES])
                del aligned[:FRAME_BYTES]
                t = time.monotonic()
                level = rms_pcm(frame)

                if args.debug and t >= debug_at:
                    print(f"[Mic] RMS={level} call={'on' if call else 'off'}")
                    debug_at = t + 1

                echo_muted = (t < mute_until_after_close or
                              (not args.barge_in and call is not None and t < call.mute_until()))
                speech = level > args.threshold and not echo_muted
                if speech:
                    loud_count += 1
                    last_voice = t
                else:
                    loud_count = 0

                if call is None:
                    pre_roll.append(SILENCE if echo_muted else frame)
                    if loud_count < START_FRAMES or t < retry_at:
                        continue
                    try:
                        call = start_call(key, assistant_id, esp)
                        # Preserve the opening syllable instead of dropping it.
                        for older_frame in pre_roll:
                            call.ws.send_binary(older_frame)
                        pre_roll.clear()
                        last_voice = time.monotonic()
                    except Exception as exc:
                        if call is not None:
                            call.close("initial audio failed")
                            call = None
                        print(f"[Vapi] Start failed: {str(exc)[:240]}")
                        retry_at = time.monotonic() + RETRY_SEC
                        loud_count = 0
                    continue

                # Half-duplex microphone gating prevents speaker -> mic echo.
                try:
                    call.ws.send_binary(SILENCE if echo_muted else frame)
                except Exception as exc:
                    print(f"[Vapi] Microphone send failed: {exc}")
                    mute_until_after_close = max(mute_until_after_close, call.mute_until())
                    call.close("mic send failure")
                    call = None
                    retry_at = time.monotonic() + RETRY_SEC
    finally:
        if call is not None:
            call.close("ESP32 disconnected")
        # Reader is daemonized and exits when the socket closes.


def main() -> None:
    ap = argparse.ArgumentParser(description="ESP32 raw PCM <-> Vapi WebSocket")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=5000)
    ap.add_argument("--threshold", type=float, default=500)
    ap.add_argument("--idle", type=float, default=45)
    ap.add_argument("--max-call", type=float, default=300,
                    help="Maximum billable call duration in seconds")
    ap.add_argument("--barge-in", action="store_true", help="Forward mic during replies (echo risk)")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()
    if args.idle <= 0 or args.max_call <= 0 or args.threshold < 0:
        ap.error("idle/max-call must be positive; threshold must be nonnegative")

    key = os.getenv("VAPI_API_KEY")
    assistant_id = os.getenv("VAPI_ASSISTANT_ID")
    if not key or not assistant_id:
        ap.error("Set VAPI_API_KEY and VAPI_ASSISTANT_ID first")

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((args.host, args.port))
        server.listen(1)
        server.settimeout(1)
        print(f"Listening on {args.host}:{args.port}; speak to start a Vapi call")
        try:
            while True:
                try:
                    esp, addr = server.accept()
                except socket.timeout:
                    continue
                print(f"[ESP32] Connected: {addr[0]}")
                with esp:
                    esp.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    handle_esp(esp, args, key, assistant_id)
                print("[ESP32] Disconnected")
        except KeyboardInterrupt:
            print("\nStopped.")


if __name__ == "__main__":
    main()
