#!/usr/bin/env python3
"""
a9_manager.py - A9 (Linklemo / PPRPC) 本地設定與即時串流管理小工具

功能：
1. 自動偵測目前連線的 A9 AP (或指定 UniFi 內網 IP)，取得 DID / 韌體 / Secret / 硬體能力
2. 自動查詢 AP MAC (BSSID) 並預判連上 Wi-Fi 後的 STA MAC (last_octet XOR 0x01)
3. 即時預覽畫面 (/stream.mjpg) 與麥克風聲音 (/audio.wav)，可隨時開啟或關閉串流釋放連線
4. 直接透過 PPRPC WifiSet (Cmd 2602) 將指定 2.4GHz Wi-Fi SSID 與密碼寫入攝影機
5. 自動產生 Home Assistant (INO-A9 Local Bridge) YAML 設定片段
"""

import argparse
import base64
import ipaddress
import json
import os
import re
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(sys.executable)
    BUNDLE_DIR = getattr(sys, "_MEIPASS", BASE_DIR)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    BUNDLE_DIR = BASE_DIR

# Load .env next to executable/script if A9_PREKEY is not already set
if not os.environ.get("A9_PREKEY"):
    for _env_path in (os.path.join(BASE_DIR, ".env"), os.path.join(BASE_DIR, "A9", ".env")):
        if os.path.isfile(_env_path):
            try:
                with open(_env_path, encoding="utf-8") as _f:
                    for _line in _f:
                        _line = _line.strip()
                        if _line and not _line.startswith("#") and "=" in _line:
                            _k, _v = _line.split("=", 1)
                            if _k.strip() == "A9_PREKEY" and _v.strip():
                                os.environ["A9_PREKEY"] = _v.strip().strip('"').strip("'")
                                break
            except OSError:
                pass
            if os.environ.get("A9_PREKEY"):
                break

A9_DIR = os.path.join(BUNDLE_DIR, "A9")
if not os.path.isdir(A9_DIR):
    A9_DIR = os.path.join(BASE_DIR, "A9")
if A9_DIR not in sys.path:
    sys.path.insert(0, A9_DIR)

import a9_discover as D
import a9_proto as P

try:
    import broadlink
except ImportError:
    broadlink = None

CMD_WIFISCAN = 2601
CMD_WIFISET = 2602
CMD_WIFIGET = 2603
CMD_AUDIOPLAY = 2614
CMD_AUDIOPAUSE = 2615
CMD_IRCUTSET = 2635


def decode_alaw(data: bytes) -> bytes:
    """Decode 8kHz G.711 A-law bytes to 16-bit signed little-endian PCM."""
    pcm = bytearray()
    for value in data:
        value ^= 0x55
        sample = (value & 0x0F) << 4
        segment = (value & 0x70) >> 4
        if segment == 0:
            sample += 8
        else:
            sample += 0x108
            sample <<= segment - 1
        if not (value & 0x80):
            sample = -sample
        pcm.extend(struct.pack("<h", sample))
    return bytes(pcm)


def wav_header_8k_mono() -> bytes:
    """Return a streaming 44-byte WAV header for 8000Hz 16-bit mono PCM."""
    sample_rate = 8000
    channels = 1
    bits_per_sample = 16
    byte_rate = sample_rate * channels * bits_per_sample // 8
    block_align = channels * bits_per_sample // 8
    data_size = 0x7FFF0000
    riff_size = data_size + 36
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        riff_size,
        b"WAVE",
        b"fmt ",
        16,
        1,  # PCM
        channels,
        sample_rate,
        byte_rate,
        block_align,
        bits_per_sample,
        b"data",
        data_size,
    )


def get_windows_wifi_gateway() -> str | None:
    """Return the default gateway IP of the Windows Wi-Fi interface if up."""
    try:
        out = subprocess.check_output(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "(Get-NetIPConfiguration -InterfaceAlias 'Wi-Fi' -ErrorAction SilentlyContinue).IPv4DefaultGateway.NextHop",
            ],
            text=True,
            timeout=4,
            stderr=subprocess.DEVNULL,
        ).strip()
        if out and re.match(r"^\d+\.\d+\.\d+\.\d+$", out):
            return out
    except Exception:
        pass
    return None


def get_mac_info(ip: str) -> dict:
    """Query ARP table and Windows WLAN BSSID for the target IP, and predict STA MAC."""
    ap_mac = None
    try:
        out = subprocess.check_output(["arp", "-a", ip], text=True, timeout=3, errors="replace")
        m = re.search(r"([0-9a-fA-F]{2}(?:-[0-9a-fA-F]{2}){5})", out)
        if m:
            ap_mac = m.group(1).replace("-", ":").lower()
    except Exception:
        pass

    ssid = None
    bssid = None
    try:
        out = subprocess.check_output(["netsh", "wlan", "show", "interfaces"], text=True, timeout=3, errors="replace")
        m_ssid = re.search(r"^\s*SSID\s*:\s*(.+)$", out, re.MULTILINE)
        m_bssid = re.search(r"^\s*BSSID\s*:\s*([0-9a-fA-F:]{17})", out, re.MULTILINE)
        if m_ssid:
            ssid = m_ssid.group(1).strip()
        if m_bssid:
            bssid = m_bssid.group(1).strip().lower()
    except Exception:
        pass

    is_ap_mode = ip.startswith("192.168.9.") or bool(ssid and ssid.startswith("LLM_"))
    ref_mac = (ap_mac or bssid) if is_ap_mode else None
    predicted_sta_mac = None
    if ref_mac:
        parts = ref_mac.split(":")
        last = int(parts[-1], 16) ^ 0x01
        predicted_sta_mac = ":".join(parts[:-1] + [f"{last:02x}"])

    return {
        "is_ap_mode": is_ap_mode,
        "arp_mac": ap_mac,
        "wifi_ssid": ssid,
        "wifi_bssid": bssid,
        "predicted_sta_mac": predicted_sta_mac,
    }


def get_saved_wifi_profiles() -> list[dict]:
    """Read Windows saved Wi-Fi profiles and their clear-text passwords locally."""
    profiles = []
    try:
        out = subprocess.check_output(
            ["netsh", "wlan", "show", "profiles"],
            text=True,
            timeout=5,
            errors="replace",
        )
        names = re.findall(
            r"(?:All User Profile|所有使用者設定檔)\s*:\s*(.+)",
            out,
        )
        seen = set()
        for raw in names:
            name = raw.strip()
            if not name or name in seen or name.startswith("LLM_"):
                continue
            seen.add(name)
            pwd = ""
            try:
                detail = subprocess.check_output(
                    ["netsh", "wlan", "show", "profile", f"name={name}", "key=clear"],
                    text=True,
                    timeout=3,
                    errors="replace",
                )
                m = re.search(r"(?:Key Content|金鑰內容)\s*:\s*(.+)", detail)
                if m:
                    pwd = m.group(1).strip()
            except Exception:
                pass
            profiles.append({"ssid": name, "password": pwd})
    except Exception:
        pass
    return profiles


def _open_control_session(ip: str, did: str, secret: str, timeout: float = 6.0):
    """Connect TCP 20190, run LanAuth + SyncConn(106), and return (sock, reader, session_key, next_seq)."""
    s = socket.create_connection((ip, P.PORT), timeout=timeout)
    rdr = P.FrameReader(s)
    seq = 3

    auth_pt = P.pb_field_bytes(2, did.encode()) + P.pb_field_bytes(3, secret.encode())
    s.sendall(P.build_ctrl(seq, P.CMD_LANAUTH, auth_pt))
    seq += 1

    session_key = None
    deadline = time.time() + timeout
    while time.time() < deadline:
        mt, _, body = rdr.next_frame(timeout=max(0.2, deadline - time.time()))
        if mt != 4:
            continue
        cmd, rseq, rpc, ct = P.ctrl_exhdr(body)
        if cmd == P.CMD_LANAUTH and rpc == 1:
            pt = P.ctrl_decrypt(cmd, rseq, rpc, ct)
            f = P.pb_parse(pt) if pt else {}
            k = f.get(1, [None])[0]
            if isinstance(k, bytes):
                session_key = k
            break
    if not session_key:
        s.close()
        raise RuntimeError("LanAuth 認證失敗（請確認攝影機沒有被其他裝置或串流佔用）")

    # SyncConn (106)
    s.sendall(P.build_ctrl(seq, P.CMD_HELLO, P.pb_varint_field(1, 1)))
    seq += 1
    return s, rdr, session_key, seq


class CameraManager:
    def __init__(self):
        self.lock = threading.Lock()
        self.cond = threading.Condition()
        self.audio_cond = threading.Condition()

        self.device = None  # dict: did, ip, port, fw, secret, skill, mac_info
        self.streaming = False
        self.audio_enabled = False
        self.connected = False
        self.last_error = None
        self.worker_thread = None
        self.stop_event = threading.Event()

        self.latest_jpeg = None
        self.frame_seq = 0
        self.last_frame_ts = 0.0

        self.audio_chunks = []
        self.audio_seq = 0
        self.audio_bytes = 0
        self.pending_ir_mode = None

    def _discover_multi_nic(self, target_input: str | None) -> list[dict]:
        """Discover A9 across all active Windows NICs, optional CIDR subnet, or single IP."""
        pkt = D.ping_packet()
        found = {}

        def _scan_targets(bind_ip: str, dst_ips: list[str], wait: float = 1.2):
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            if hasattr(socket, "SIO_UDP_CONNRESET"):
                try:
                    s.ioctl(socket.SIO_UDP_CONNRESET, False)
                except OSError:
                    pass
            try:
                s.bind((bind_ip, 0))
            except OSError:
                s.bind(("", 0))
            s.settimeout(0.25)
            try:
                for dst in dst_ips:
                    try:
                        s.sendto(pkt, (dst, P.PORT))
                    except OSError:
                        pass
                end = time.time() + wait
                while time.time() < end:
                    try:
                        data, addr = s.recvfrom(65535)
                    except (socket.timeout, ConnectionResetError, OSError):
                        continue
                    dev = D.parse_reply(data)
                    if dev:
                        dev["ip"] = addr[0]
                        dev["port"] = addr[1]
                        found[dev["did"]] = dev
            finally:
                s.close()

        # Case 1: Comma-separated IPs / CIDRs, or single CIDR / IP
        if target_input:
            tokens = [t.strip() for t in re.split(r"[,;\s]+", target_input) if t.strip()]
            hosts = []
            for tok in tokens:
                if "/" in tok:
                    net = ipaddress.ip_network(tok, strict=False)
                    hosts.extend(str(h) for h in net.hosts())
                else:
                    hosts.append(tok)
            if hosts:
                _scan_targets("", hosts, wait=2.0)
                return list(found.values())

        # Case 2: Auto-scan all active IPv4 interfaces (fixes multi-NIC Windows & multiple cameras)
        local_ips = []
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                ip = info[4][0]
                if not ip.startswith("127.") and not ip.startswith("169.254.") and ip not in local_ips:
                    local_ips.append(ip)
        except Exception:
            pass

        gw = get_windows_wifi_gateway()
        for lip in local_ips:
            prefix = ".".join(lip.split(".")[:3])
            dsts = ["255.255.255.255", f"{prefix}.255", "192.168.9.252"]
            if gw and gw not in dsts:
                dsts.append(gw)
            _scan_targets(lip, dsts, wait=1.0)

        if found:
            return list(found.values())

        # Fallback: unicast /24 scan on each active local subnet
        for lip in local_ips:
            prefix = ".".join(lip.split(".")[:3])
            hosts = [f"{prefix}.{i}" for i in range(1, 255)]
            _scan_targets(lip, hosts, wait=1.5)

        return list(found.values())

    def discover_camera(self, target_ip: str | None = None) -> dict:
        try:
            prekey = P.ctrl_prekey().decode("ascii", "replace")
        except SystemExit:
            raise RuntimeError("尚未設定 A9_PREKEY！請先在右下角「🔑 關於 A9_PREKEY 設定」貼上金鑰並按「💾 儲存金鑰」。")

        target_ip = target_ip.strip() if target_ip else None
        devs = self._discover_multi_nic(target_ip)
        if not devs:
            hint = target_ip or "所有本機網卡與 AP (192.168.9.252)"
            raise RuntimeError(f"在 {hint} 找不到 A9 攝影機 (Port 20190 未回應；若在不同 VLAN 請輸入網段如 192.168.20.0/24 或用逗號分隔多個 IP/網段)")

        devices = []
        for dev in sorted(devs, key=lambda x: x["ip"]):
            mac_info = get_mac_info(dev["ip"])
            skill = dev.get("skill") or {}
            mconf = (skill.get("mconf") or [{}])[0].get("conf", {})
            devices.append({
                "did": dev["did"],
                "ip": dev["ip"],
                "port": dev.get("port", P.PORT),
                "fw": dev.get("fw", ""),
                "secret": dev.get("secret", ""),
                "mic": bool(mconf.get("mic", 0)),
                "sdcard": bool(mconf.get("sdcard", 0)),
                "ircut": bool(mconf.get("ircut_level", 0)),
                "mac_info": mac_info,
            })

        with self.lock:
            self.devices = devices
            self.device = devices[0]
            self.last_error = None
        return {"devices": devices, "count": len(devices), "prekey": prekey, **devices[0]}

    def select_device(self, did: str) -> dict:
        self.stop_stream()
        with self.lock:
            devs = getattr(self, "devices", [])
            for d in devs:
                if d["did"] == did:
                    self.device = d
                    self.last_error = None
                    return d
        raise RuntimeError(f"找不到指定的裝置 {did}")

    def start_stream(self, with_audio: bool = False):
        with self.lock:
            if not self.device:
                raise RuntimeError("請先偵測攝影機")
            self.audio_enabled = with_audio
            if self.streaming:
                return
            self.stop_event.clear()
            self.streaming = True
            self.last_error = None
            self.worker_thread = threading.Thread(target=self._stream_loop, daemon=True)
            self.worker_thread.start()

    def stop_stream(self):
        with self.lock:
            if not self.streaming:
                return
            self.stop_event.set()
            t = self.worker_thread
        if t and t.is_alive():
            t.join(timeout=3.0)
        with self.lock:
            self.streaming = False
            self.connected = False
            self.worker_thread = None
        time.sleep(0.4)

    def set_audio(self, enable: bool):
        with self.lock:
            self.audio_enabled = enable

    def set_ir_mode(self, mode: int):
        with self.lock:
            self.pending_ir_mode = mode

    def _stream_loop(self):
        while not self.stop_event.is_set():
            dev = self.device
            if not dev:
                break
            s = None
            try:
                s, rdr, session_key, seq = _open_control_session(
                    dev["ip"], dev["did"], dev["secret"], timeout=6.0
                )
                last_video_avseq = 0
                frags = []
                in_frame = False
                audio_sent = False

                def process(mt, body):
                    nonlocal seq, last_video_avseq, frags, in_frame
                    if mt == 4:
                        cmd, rseq, rpc, ct = P.ctrl_exhdr(body)
                        if cmd == P.CMD_PING and rpc == 0:
                            pt = P.pb_varint_field(1, int(time.time()))
                            if last_video_avseq:
                                pt += P.pb_varint_field(4, last_video_avseq)
                            s.sendall(P.build_ctrl(rseq, P.CMD_PING, pt, flag=0x0D))
                        return
                    if mt != 6 or not body:
                        return
                    subtype = body[0] & 0x7F
                    frame_start = bool(body[0] & 0x80)
                    if subtype == 21:
                        try:
                            _, _, _, _, _, data = P.media_exhdr(body)
                            if self.audio_enabled:
                                pcm = decode_alaw(data)
                                with self.audio_cond:
                                    self.audio_seq += 1
                                    self.audio_chunks.append((self.audio_seq, pcm))
                                    self.audio_bytes += len(pcm)
                                    while self.audio_bytes > 32000 and self.audio_chunks:
                                        _, old = self.audio_chunks.pop(0)
                                        self.audio_bytes -= len(old)
                                    self.audio_cond.notify_all()
                        except Exception:
                            pass
                        return
                    if subtype != 4:
                        return
                    if frame_start:
                        try:
                            _, _, last_video_avseq, _, _, _ = P.media_exhdr(body)
                        except Exception:
                            pass
                        if in_frame and frags:
                            jpg = P.decrypt_media_frame(frags, session_key)
                            if jpg:
                                with self.cond:
                                    self.latest_jpeg = jpg
                                    self.frame_seq += 1
                                    self.last_frame_ts = time.time()
                                    self.cond.notify_all()
                        frags = [body]
                        in_frame = True
                    elif in_frame:
                        frags.append(body)

                # Pump initial pings
                end = time.time() + 0.35
                while time.time() < end and not self.stop_event.is_set():
                    try:
                        mt, _, body = rdr.next_frame(timeout=0.1)
                        process(mt, body)
                    except TimeoutError:
                        pass

                # Start VideoPlay (2610)
                s.sendall(P.build_ctrl(seq, P.CMD_VIDEOPLAY, b""))
                seq += 1
                self.connected = True
                self.last_error = None
                last_ping = 0.0

                while not self.stop_event.is_set():
                    now = time.time()
                    if self.audio_enabled and not audio_sent:
                        s.sendall(P.build_ctrl(seq, CMD_AUDIOPLAY, b""))
                        seq += 1
                        audio_sent = True
                    elif not self.audio_enabled and audio_sent:
                        s.sendall(P.build_ctrl(seq, CMD_AUDIOPAUSE, b""))
                        seq += 1
                        audio_sent = False

                    if self.pending_ir_mode is not None:
                        mode = self.pending_ir_mode
                        self.pending_ir_mode = None
                        pt = P.pb_varint_field(1, 0) + P.pb_varint_field(2, mode)
                        s.sendall(P.build_ctrl(seq, CMD_IRCUTSET, pt))
                        seq += 1

                    if now - last_ping >= 0.5:
                        pt = P.pb_varint_field(1, int(now))
                        if last_video_avseq:
                            pt += P.pb_varint_field(4, last_video_avseq)
                        s.sendall(P.build_ctrl(seq, P.CMD_PING, pt))
                        seq += 1
                        last_ping = now

                    try:
                        mt, _, body = rdr.next_frame(timeout=0.2)
                        process(mt, body)
                    except TimeoutError:
                        continue
            except Exception as exc:
                self.connected = False
                self.last_error = str(exc)
                if not self.stop_event.is_set():
                    time.sleep(1.5)
            finally:
                self.connected = False
                if s:
                    try:
                        s.close()
                    except OSError:
                        pass

    def configure_wifi(self, ssid: str, password: str) -> dict:
        if not ssid:
            raise RuntimeError("Wi-Fi SSID 不可為空")
        with self.lock:
            dev = self.device
        if not dev:
            raise RuntimeError("請先偵測攝影機")

        # Must release any active streaming session first (camera allows only 1 TCP session)
        self.stop_stream()

        s, rdr, _, seq = _open_control_session(dev["ip"], dev["did"], dev["secret"], timeout=6.0)
        try:
            # Pump briefly for initial heartbeat
            end = time.time() + 0.35
            while time.time() < end:
                try:
                    mt, _, body = rdr.next_frame(timeout=0.1)
                    if mt == 4:
                        cmd, rseq, rpc, _ = P.ctrl_exhdr(body)
                        if cmd == P.CMD_PING and rpc == 0:
                            s.sendall(P.build_ctrl(rseq, P.CMD_PING, P.pb_varint_field(1, int(time.time())), flag=0x0D))
                except TimeoutError:
                    pass

            # Send WifiSet (2602): f1=0, f2=ssid, f3=password
            pt = (
                P.pb_varint_field(1, 0)
                + P.pb_field_bytes(2, ssid.encode("utf-8"))
                + P.pb_field_bytes(3, password.encode("utf-8"))
            )
            s.sendall(P.build_ctrl(seq, CMD_WIFISET, pt))
            seq += 1

            # Wait up to 3s for ack (or socket close as camera switches from AP to STA)
            ack_ok = False
            deadline = time.time() + 3.0
            while time.time() < deadline:
                try:
                    mt, _, body = rdr.next_frame(timeout=0.4)
                    if mt == 4:
                        cmd, _, rpc, _ = P.ctrl_exhdr(body)
                        if cmd == CMD_WIFISET and rpc == 1:
                            ack_ok = True
                            break
                except (TimeoutError, ConnectionError, OSError):
                    ack_ok = True
                    break

            return {
                "ok": True,
                "ack": ack_ok,
                "message": f"已送出 Wi-Fi 設定 ({ssid})！攝影機即將關閉熱點並嘗試連入 UniFi。",
            }
        finally:
            try:
                s.close()
            except OSError:
                pass


def get_wifi_nic_info() -> dict:
    """Return current Windows Wi-Fi adapter IPv4 address, subnet broadcast, and connected SSID."""
    ip = None
    bcast = None
    ssid = None
    try:
        out = subprocess.check_output(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "$a = Get-NetIPAddress -InterfaceAlias 'Wi-Fi' -AddressFamily IPv4 -ErrorAction SilentlyContinue | Select-Object -First 1; if ($a) { \"$($a.IPAddress)/$($a.PrefixLength)\" }",
            ],
            text=True,
            timeout=4,
            stderr=subprocess.DEVNULL,
        ).strip()
        if out and "/" in out:
            iface = ipaddress.ip_interface(out)
            ip = str(iface.ip)
            bcast = str(iface.network.broadcast_address)
    except Exception:
        pass
    try:
        out = subprocess.check_output(["netsh", "wlan", "show", "interfaces"], text=True, timeout=3, errors="replace")
        m = re.search(r"^\s*SSID\s*:\s*(.+)$", out, re.MULTILINE)
        if m:
            ssid = m.group(1).strip()
    except Exception:
        pass
    return {"ip": ip, "broadcast": bcast, "ssid": ssid}


def broadlink_setup_ap(ssid: str, password: str, security_mode: int = 3, target_bcast: str | None = None) -> dict:
    """Send 136-byte Broadlink AP setup packet (UDP port 80) over the Wi-Fi interface."""
    if not ssid:
        raise RuntimeError("Wi-Fi SSID 不可為空")
    ssid_b = ssid.encode("utf-8")
    pwd_b = password.encode("utf-8")
    if len(ssid_b) > 32:
        raise RuntimeError("SSID 長度不可超過 32 bytes")
    if len(pwd_b) > 32:
        raise RuntimeError("密碼長度不可超過 32 bytes")

    nic = get_wifi_nic_info()
    bind_ip = nic.get("ip") or ""
    bcast_ip = (target_bcast or "").strip() or nic.get("broadcast") or "255.255.255.255"

    payload = bytearray(0x88)
    payload[0x26] = 0x14
    payload[68:68 + len(ssid_b)] = ssid_b
    payload[100:100 + len(pwd_b)] = pwd_b
    payload[0x84] = len(ssid_b)
    payload[0x85] = len(pwd_b)
    payload[0x86] = int(security_mode)

    checksum = (0xBEAF + sum(payload)) & 0xFFFF
    payload[0x20] = checksum & 0xFF
    payload[0x21] = checksum >> 8

    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    try:
        if bind_ip:
            s.bind((bind_ip, 0))
        else:
            s.bind(("", 0))
        for _ in range(3):
            s.sendto(payload, (bcast_ip, 80))
            time.sleep(0.1)
    finally:
        s.close()

    return {
        "ok": True,
        "bind_ip": bind_ip or "auto",
        "broadcast": bcast_ip,
        "connected_ssid": nic.get("ssid"),
        "message": f"已透過 Wi-Fi 網卡 ({bind_ip or 'auto'}) 送出 136-byte Broadlink 配網封包至 {bcast_ip}:80！若 BroadLink 熱點在幾秒內消失，代表已成功接收並連往「{ssid}」。",
    }


MGR = CameraManager()


class BroadlinkManager:
    def __init__(self):
        self.devices = {}  # ip -> broadlink.Device
        self.lock = threading.Lock()
        self.cancel_learn = threading.Event()

    def _require_pkg(self):
        if broadlink is None:
            raise RuntimeError("尚未安裝 broadlink 套件，請先執行：python -m pip install broadlink")

    def _get_authed(self, ip: str):
        self._require_pkg()
        with self.lock:
            dev = self.devices.get(ip)
        if dev is None:
            dev = broadlink.hello(ip, timeout=4)
        if not dev.auth():
            raise RuntimeError(f"無法本地認證 {ip}（可能已被 Broadlink 雲端鎖定）")
        with self.lock:
            self.devices[ip] = dev
        return dev

    def discover(self, target_ip: str | None = None) -> list[dict]:
        self._require_pkg()
        found = {}
        if target_ip and target_ip.strip():
            tokens = [t.strip() for t in re.split(r"[,;\s]+", target_ip.strip()) if t.strip()]
            for tok in tokens:
                try:
                    dev = broadlink.hello(tok, timeout=3)
                    found[dev.host[0]] = dev
                except Exception:
                    pass
        else:
            local_ips = []
            try:
                for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                    ip = info[4][0]
                    if not ip.startswith("127.") and not ip.startswith("169.254.") and ip not in local_ips:
                        local_ips.append(ip)
            except Exception:
                pass
            if not local_ips:
                local_ips = [None]
            for lip in local_ips:
                bcast = f"{'.'.join(lip.split('.')[:3])}.255" if lip else "255.255.255.255"
                for dst in (bcast, "255.255.255.255"):
                    try:
                        devs = broadlink.discover(timeout=2, local_ip_address=lip, discover_ip_address=dst)
                        for d in devs:
                            found[d.host[0]] = d
                    except Exception:
                        pass

        if not found:
            raise RuntimeError("找不到 Broadlink 設備（若跨網段請直接輸入設備 IP）")

        results = []
        for ip, dev in sorted(found.items()):
            authed = False
            err = None
            try:
                authed = bool(dev.auth())
            except Exception as exc:
                err = str(exc)
            with self.lock:
                self.devices[ip] = dev
            mac_str = dev.mac.hex(":") if isinstance(dev.mac, (bytes, bytearray)) else str(dev.mac)
            results.append({
                "ip": ip,
                "mac": mac_str,
                "model": getattr(dev, "model", "") or getattr(dev, "type", "Broadlink"),
                "name": getattr(dev, "name", "") or getattr(dev, "model", "Broadlink"),
                "devtype": hex(getattr(dev, "devtype", 0)),
                "is_locked": bool(getattr(dev, "is_locked", False)),
                "authed": authed,
                "error": err,
            })
        return results

    def learn_ir(self, ip: str, timeout: float = 15.0) -> str:
        self.cancel_learn.clear()
        dev = self._get_authed(ip)
        if not hasattr(dev, "enter_learning"):
            raise RuntimeError("此 Broadlink 型號不支援紅外線學碼")
        dev.enter_learning()
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.cancel_learn.is_set():
                raise RuntimeError("已取消紅外線學碼")
            time.sleep(0.35)
            try:
                data = dev.check_data()
                if data:
                    return "b64:" + base64.b64encode(data).decode("ascii")
            except Exception:
                pass
        raise RuntimeError("紅外線學碼逾時（15 秒內未收到遙控器訊號）")

    def learn_rf(self, ip: str, timeout: float = 15.0) -> dict:
        self.cancel_learn.clear()
        dev = self._get_authed(ip)
        if not hasattr(dev, "sweep_frequency"):
            raise RuntimeError("此 Broadlink 型號不支援 RF 射頻學碼（需 Pro 版如 RM4 Pro / RM Pro+）")
        dev.sweep_frequency()
        freq = None
        try:
            deadline = time.time() + timeout
            while time.time() < deadline:
                if self.cancel_learn.is_set():
                    raise RuntimeError("已取消 RF 學碼")
                time.sleep(0.35)
                try:
                    found, f_val = dev.check_frequency()
                    if found:
                        freq = f_val
                        break
                except Exception:
                    pass
            if freq is None:
                raise RuntimeError("RF 掃頻逾時（請按住實體遙控器按鍵約 2~3 秒）")

            time.sleep(0.3)
            dev.find_rf_packet()
            deadline2 = time.time() + 10.0
            while time.time() < deadline2:
                if self.cancel_learn.is_set():
                    raise RuntimeError("已取消 RF 學碼")
                time.sleep(0.35)
                try:
                    data = dev.check_data()
                    if data:
                        return {"code": "b64:" + base64.b64encode(data).decode("ascii"), "freq": freq}
                except Exception:
                    pass
            raise RuntimeError("已掃到頻率但抓碼逾時，請在掃頻後短按一次遙控器按鍵")
        finally:
            try:
                dev.cancel_sweep_frequency()
            except Exception:
                pass

    def send_code(self, ip: str, code: str):
        dev = self._get_authed(ip)
        raw_b64 = code.strip()
        if raw_b64.startswith("b64:"):
            raw_b64 = raw_b64[4:]
        data = base64.b64decode(raw_b64)
        dev.send_data(data)


BL_MGR = BroadlinkManager()

SMARTIR_DOCS = {
    "climate": "https://raw.githubusercontent.com/smartHomeHub/SmartIR/master/docs/CLIMATE.md",
    "media_player": "https://raw.githubusercontent.com/smartHomeHub/SmartIR/master/docs/MEDIA_PLAYER.md",
    "fan": "https://raw.githubusercontent.com/smartHomeHub/SmartIR/master/docs/FAN.md",
    "light": "https://raw.githubusercontent.com/smartHomeHub/SmartIR/master/docs/LIGHT.md",
}
_SMARTIR_CACHE: dict[str, dict] = {}


def fetch_smartir_catalog(dev_type: str) -> dict:
    """Fetch and parse SmartIR Markdown catalog by type into {brand: [{code, models}]}."""
    if dev_type not in SMARTIR_DOCS:
        raise RuntimeError(f"不支援的類型：{dev_type}")
    if dev_type in _SMARTIR_CACHE:
        return _SMARTIR_CACHE[dev_type]

    req = urllib.request.Request(SMARTIR_DOCS[dev_type], headers={"User-Agent": "A9-Broadlink-Tool/1.0"})
    with urllib.request.urlopen(req, timeout=12) as resp:
        text = resp.read().decode("utf-8", "replace")

    brands: dict[str, list[dict]] = {}
    cur_brand = None
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("###"):
            cur_brand = s.lstrip("#").strip()
            continue
        if cur_brand and s.startswith("|"):
            m = re.match(r"^\|\s*\[(\d+)\]\([^)]+\)\s*\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|", s)
            if m and "broadlink" in m.group(3).lower():
                models_clean = re.sub(r"<br\s*/?>", ", ", m.group(2).strip(), flags=re.IGNORECASE)
                brands.setdefault(cur_brand, []).append({
                    "code": m.group(1),
                    "models": models_clean,
                })

    _SMARTIR_CACHE[dev_type] = brands
    return brands


def _flatten_smartir_cmds(obj, prefix: str = "") -> list[tuple[str, str]]:
    out = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            nxt = f"{prefix} {k}".strip() if prefix else str(k)
            out.extend(_flatten_smartir_cmds(v, nxt))
    elif isinstance(obj, str) and obj.strip():
        out.append((prefix, obj.strip()))
    return out


def fetch_smartir_remote(dev_type: str, code: str) -> dict:
    """Download SmartIR Broadlink JSON code file and return clickable buttons."""
    if dev_type not in SMARTIR_DOCS:
        raise RuntimeError("不支援的類型")
    url = f"https://raw.githubusercontent.com/smartHomeHub/SmartIR/master/codes/{dev_type}/{code}.json"
    req = urllib.request.Request(url, headers={"User-Agent": "A9-Broadlink-Tool/1.0"})
    with urllib.request.urlopen(req, timeout=12) as resp:
        data = json.loads(resp.read().decode("utf-8", "replace"))

    cmds = _flatten_smartir_cmds(data.get("commands", {}))
    if dev_type == "climate" and len(cmds) > 36:
        # Prioritize off + auto fan modes + common 22-28C temperatures
        preferred = []
        others = []
        for lbl, b64 in cmds:
            low = lbl.lower()
            if low == "off" or ("auto" in low and any(t in low for t in ("23", "24", "25", "26", "27", "28"))):
                preferred.append((lbl, b64))
            else:
                others.append((lbl, b64))
        cmds = (preferred + others)[:36]

    icon_map = {"climate": "❄️", "media_player": "📺", "fan": "🌀", "light": "💡"}
    default_icon = icon_map.get(dev_type, "🔘")
    buttons = []
    for lbl, b64 in cmds:
        code_str = b64 if b64.startswith("b64:") else "b64:" + b64
        ic = "⚡" if lbl.lower() in ("off", "on", "power", "turn_on", "turn_off") else default_icon
        buttons.append({
            "id": f"sir_{code}_{len(buttons)}",
            "icon": ic,
            "label": lbl,
            "mode": "IR",
            "code": code_str,
            "freq": None,
        })

    return {
        "manufacturer": data.get("manufacturer", ""),
        "models": data.get("supportedModels", []),
        "code": code,
        "type": dev_type,
        "buttons": buttons,
    }

HTML_PAGE = r"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Chaotic IoT Toolkit — A9 攝影機 & Broadlink 本地管理工具</title>
<style>
  :root { --bg:#0f172a; --card:#1e293b; --border:#334155; --text:#f1f5f9; --muted:#94a3b8; --accent:#38bdf8; --ok:#22c55e; --warn:#f59e0b; --danger:#ef4444; }
  * { box-sizing:border-box; }
  body { margin:0; font-family:system-ui,-apple-system,"Segoe UI",sans-serif; background:var(--bg); color:var(--text); line-height:1.5; }
  .wrap { max-width:1100px; margin:24px auto; padding:0 16px; }
  h1 { font-size:1.4rem; margin:0 0 16px; display:flex; align-items:center; gap:10px; }
  .badge { font-size:0.75rem; padding:3px 8px; border-radius:999px; background:#0284c7; color:#fff; }
  .grid { display:grid; grid-template-columns:1fr 1fr; gap:16px; }
  @media(max-width:860px){ .grid { grid-template-columns:1fr; } }
  .card { background:var(--card); border:1px solid var(--border); border-radius:12px; padding:16px; }
  .card h2 { font-size:1.05rem; margin:0 0 12px; color:var(--accent); border-bottom:1px solid var(--border); padding-bottom:8px; }
  .row { display:flex; gap:8px; align-items:center; flex-wrap:wrap; margin-bottom:10px; }
  input[type=text], input[type=password] { background:#0f172a; color:var(--text); border:1px solid var(--border); border-radius:8px; padding:8px 10px; font-size:0.92rem; flex:1; min-width:140px; }
  button { border:none; border-radius:8px; padding:8px 14px; font-size:0.9rem; font-weight:600; cursor:pointer; background:var(--accent); color:#0f172a; transition:opacity .15s; }
  button:hover { opacity:.9; }
  button.sec { background:#475569; color:#fff; }
  button.ok { background:var(--ok); color:#052e16; }
  button.danger { background:var(--danger); color:#fff; }
  button.warn { background:var(--warn); color:#1c1917; }
  button:disabled { opacity:.45; cursor:not-allowed; }
  .kv { display:grid; grid-template-columns:130px 1fr; gap:6px 10px; font-size:0.9rem; }
  .kv .k { color:var(--muted); }
  .kv .v { font-family:ui-monospace,Consolas,monospace; word-break:break-all; }
  .video-box { background:#000; border-radius:10px; min-height:280px; display:flex; align-items:center; justify-content:center; overflow:hidden; border:1px solid var(--border); position:relative; }
  .video-box img { max-width:100%; max-height:420px; display:block; }
  .note { background:#0f172a; border-left:3px solid var(--accent); padding:10px 12px; border-radius:6px; font-size:0.85rem; color:#cbd5e1; margin-top:10px; }
  .note.warn { border-left-color:var(--warn); }
  pre { background:#0f172a; padding:10px; border-radius:8px; font-size:0.82rem; overflow-x:auto; border:1px solid var(--border); margin:8px 0 0; }
  .status-line { font-size:0.85rem; color:var(--muted); margin-top:8px; }
  .pill { display:inline-block; padding:2px 8px; border-radius:6px; font-size:0.78rem; font-weight:600; }
  .pill.on { background:#14532d; color:#86efac; }
  .pill.off { background:#334155; color:#cbd5e1; }
  .tabs { display:flex; gap:8px; margin-bottom:16px; border-bottom:1px solid var(--border); padding-bottom:10px; }
  .tab-btn { background:#1e293b; color:var(--muted); border:1px solid var(--border); }
  .tab-btn.active { background:var(--accent); color:#0f172a; border-color:var(--accent); }
</style>
</head>
<body>
<div class="wrap">
  <h1>🛠️ 本地 IoT 免雲端管理與配網小工具 <span class="badge">免 App · 純內網</span></h1>
  <div class="tabs">
    <button id="tabBtn-a9" class="tab-btn active" onclick="switchTab('a9')">📷 A9 攝影機管理</button>
    <button id="tabBtn-broadlink" class="tab-btn" onclick="switchTab('broadlink')">🔌 Broadlink 免雲端配網</button>
  </div>

  <div id="tab-a9" class="grid">
    <!-- 左欄：偵測 + 資訊 + MAC + HA YAML -->
    <div style="display:flex;flex-direction:column;gap:16px;">
      <div class="card">
        <h2>1. 偵測攝影機（AP 模式或 UniFi 內網 IP / 網段）</h2>
        <div class="row">
          <input type="text" id="ipInput" placeholder="留空自動掃描；或輸入 IP / 網段 (如 192.168.10.0/24, 192.168.20.0/24)">
          <button onclick="discover()">🔍 偵測 / 連線</button>
        </div>
        <div id="devTabs" class="row" style="display:none;margin-bottom:12px;"></div>
        <div id="devInfo" class="kv">
          <div class="k">狀態</div><div class="v">尚未偵測，請先連上 A9 的 LLM_ 熱點或輸入內網 IP</div>
        </div>

        <div class="note">
          <b>UniFi 防火牆與 MAC 說明：</b><br>
          • UniFi <b>不支援 MAC 萬用字元</b>（無法用 <code>c8:47:8c:*</code>）。<br>
          • <b>最省事做法</b>：在 UniFi 建一個專屬 <b>IoT VLAN + 2.4GHz Wi-Fi</b>，對整個 VLAN 設定 <b>Block Internet Out</b>，之後新買的 A9 只要連這個 Wi-Fi 就自動斷外網。<br>
          • 若要預先指定固定 IP，請用上方「<b>預判 STA MAC</b>」到 UniFi DHCP Reservation 綁定即可。
        </div>
      </div>

      <div class="card">
        <h2>2. 設定 A9 連上家裡 UniFi Wi-Fi (2.4GHz)</h2>
        <div class="row">
          <select id="savedWifiSelect" onchange="pickSavedWifi()" style="background:#0f172a;color:var(--text);border:1px solid var(--border);border-radius:8px;padding:8px 10px;font-size:0.9rem;flex:1;min-width:180px;">
            <option value="">-- 從電腦已儲存的 Wi-Fi 帶入 --</option>
          </select>
          <button class="sec" onclick="loadWifiProfiles()">🔄 重整清單</button>
        </div>
        <div class="row">
          <input type="text" id="ssid" placeholder="UniFi 2.4GHz Wi-Fi 名稱 (SSID)">
        </div>
        <div class="row">
          <input type="password" id="wifiPwd" placeholder="Wi-Fi 密碼">
          <button class="sec" onclick="togglePwd()" title="顯示/隱藏密碼">👁️</button>
          <button class="warn" onclick="setWifi()">📡 寫入 Wi-Fi 設定</button>
        </div>
        <div class="note warn">
          <b>關於自訂 IP 與錯誤退回：</b><br>
          • A9 韌體的 <code>WifiSet (2602)</code> 僅支援 DHCP 自動取得 IP（請在 UniFi 用預判 STA MAC 先綁定固定 IP）。<br>
          • 寫入後會自動關閉串流並切換網路；若密碼打錯或無法連線，<b>長按機身 MODE 鍵 15 秒</b>即可重置回 AP 模式。
        </div>
        <div id="wifiMsg" class="status-line"></div>
      </div>

      <div class="card">
        <h2>3. Home Assistant (INO-A9 Local Bridge) YAML</h2>
        <div class="row" style="justify-content:space-between;">
          <span style="font-size:0.85rem;color:var(--muted);">貼進 N100 HAOS 的 Add-on 設定（記得把 host 換成 UniFi 固定 IP）</span>
          <button class="sec" onclick="copyYaml()">📋 複製 YAML</button>
        </div>
        <pre id="haYaml"># 請先偵測攝影機...</pre>
      </div>
    </div>

    <!-- 右欄：即時畫面與聲音控制 -->
    <!-- 右欄：即時畫面與聲音控制 + 操作與急救說明 -->
    <div style="display:flex;flex-direction:column;gap:16px;">
      <div class="card">
        <h2>4. 即時畫面與聲音測試</h2>
        <div class="row">
          <button id="btnStart" class="ok" onclick="startStream()">▶ 開啟串流</button>
          <button id="btnStop" class="danger" onclick="stopStream()" disabled>⏹ 關閉串流</button>
          <button id="btnAudio" class="sec" onclick="toggleAudio()" disabled>🔇 聲音：關閉</button>
          <span id="streamBadge" class="pill off">未連線</span>
        </div>
        <div class="row">
          <span style="font-size:0.85rem;color:var(--muted);">夜視模式：</span>
          <button class="sec" onclick="setIr(3)">自動</button>
          <button class="sec" onclick="setIr(2)">日間</button>
          <button class="sec" onclick="setIr(1)">夜間</button>
        </div>

        <div class="video-box">
          <img id="videoImg" alt="尚未開啟串流" style="display:none;">
          <span id="videoPlaceholder" style="color:#64748b;">點擊「開啟串流」即可在此觀看即時畫面</span>
        </div>
        <audio id="audioPlayer" style="display:none;"></audio>
        <div id="streamStatus" class="status-line"></div>
      </div>

      <div class="card">
        <h2>5. 標準作業流程與急救恢復指南 (SOS)</h2>
        <div class="note warn" style="margin-top:0;">
          <b>🔄 如何回復原廠 AP 模式（Wi-Fi 設錯 / 找不到機器時）：</b><br>
          • 保持攝影機<b>上電開機狀態</b>，用迴紋針或手指<b>長按機身 <code>MODE</code> 鍵約 10～15 秒</b>（看到指示燈快閃或重新啟動後放開）。<br>
          • 等待約 20～30 秒重開機完成，手機/電腦就會重新掃到 <code>LLM_xxxx</code> 開頭的 Wi-Fi 熱點。
        </div>
        <div class="note">
          <b>🔑 關於 <code>A9_PREKEY</code> 設定（下載單一 .exe 新用戶必看）：</b><br>
          • 基於開源合規，公開版程式與 <code>.exe</code> 預設不含原廠共用解密金鑰 <code>A9_PREKEY</code>。<br>
          • 若偵測時出現「尚未設定 A9_PREKEY」，請開啟 <a href="https://github.com/Yeti47/cheap-shot/blob/main/docs/protocol.md" target="_blank" style="color:#38bdf8;">cheap-shot 協定文件</a>，按 <code>Ctrl+F</code> 搜尋 <code>PREKEY =</code>，複製該串 24 字元金鑰貼到下方並按儲存（會自動寫入本機 <code>.env</code>）：
          <div class="row" style="margin-top:6px;margin-bottom:0;">
            <input type="password" id="a9PrekeyInput" placeholder="貼上 A9_PREKEY 後按儲存 (會自動寫入本機 .env)" style="min-width:180px;">
            <button class="sec" onclick="saveA9Prekey()">💾 儲存金鑰</button>
          </div>
          <div id="a9PrekeyMsg" class="status-line"></div>
        </div>
        <div class="note">
          <b>🌐 跨網段掃描說明（例如電腦在 .10、攝影機在 .20）：</b><br>
          • 留空按「偵測」只會掃描本機同網段（因為路由器預設不跨 VLAN 轉發廣播）。<br>
          • 若要跨網段掃描，請在左上角輸入框直接填寫目標網段，例如 <code>192.168.20.0/24</code>（多網段可用逗號隔開：<code>192.168.10.0/24, 192.168.20.0/24</code>），本工具會記住上次輸入的網段。<br>
          • <b>UniFi 防火牆前提</b>：需允許電腦與 N100 HAOS 主動存取攝影機網段的 <b>Port 20190</b>（攝影機網段本身仍維持封鎖外網）。
        </div>
        <div class="note">
          <b>📋 未來新增多台 A9 標準步驟：</b><br>
          1. <b>電腦連 AP</b>：新機插電後，電腦 Wi-Fi 連上它的 <code>LLM_...</code> 熱點。<br>
          2. <b>偵測與預綁 IP</b>：點左上角「偵測」，複製「預判 STA MAC」，先到 UniFi 的 <b>IoT VLAN（已封鎖外網）</b> 設定固定 IP。<br>
          3. <b>寫入 Wi-Fi</b>：在「2. 設定 Wi-Fi」填入 <b>2.4GHz</b> SSID 與密碼（不支援 5GHz）並送出。<br>
          4. <b>內網驗證</b>：電腦切回內網，於左上角輸入 UniFi 分配的固定 IP 再按「偵測」並開啟串流確認。<br>
          5. <b>貼進 HAOS</b>：複製「3. HA YAML」貼進 N100 的 <code>INO-A9 Local Bridge</code> 清單即可。<br><br>
          <b>⚠️ 注意：</b>A9 同時只允許 <b>1 條</b> TCP 20190 連線；若已經被 HAOS 接走串流，本工具就會連不上（需先暫停 HAOS 該台攝影機或用本工具測試完再貼進 HAOS）。
        </div>
      </div>
    </div>
  </div>

  <!-- Broadlink 分頁 -->
  <div id="tab-broadlink" class="grid" style="display:none;">
    <div style="display:flex;flex-direction:column;gap:16px;">
      <div class="card">
        <h2>1. 免雲端 AP 配網（連上 BroadLink_WiFi_Device 時使用）</h2>
        <div class="row">
          <button onclick="loadWifiNic()">🔄 重新整理 Wi-Fi 網卡狀態</button>
        </div>
        <div id="blNicInfo" class="kv" style="margin-bottom:10px;">
          <div class="k">狀態</div><div class="v">點擊上方按鈕讀取目前 Wi-Fi 網卡 IP 與熱點名稱...</div>
        </div>
        <div class="row">
          <select id="blSavedWifiSelect" onchange="pickBlSavedWifi()" style="background:#0f172a;color:var(--text);border:1px solid var(--border);border-radius:8px;padding:8px 10px;font-size:0.9rem;flex:1;min-width:180px;">
            <option value="">-- 從電腦已儲存的 Wi-Fi 帶入 --</option>
          </select>
          <button class="sec" onclick="loadWifiProfiles()">🔄 重整清單</button>
        </div>
        <div class="row">
          <input type="text" id="blSsid" placeholder="目標 2.4GHz Wi-Fi 名稱 (SSID)">
          <input type="password" id="blPwd" placeholder="Wi-Fi 密碼">
          <button class="sec" onclick="toggleBlPwd()" title="顯示/隱藏密碼">👁️</button>
        </div>
        <div class="row">
          <select id="blSecMode" style="background:#0f172a;color:var(--text);border:1px solid var(--border);border-radius:8px;padding:8px 10px;font-size:0.9rem;flex:1;">
            <option value="3" selected>加密模式：WPA2 (預設，推薦)</option>
            <option value="4">加密模式：WPA1 / WPA2 混合</option>
            <option value="2">加密模式：WPA1</option>
            <option value="1">加密模式：WEP</option>
            <option value="0">加密模式：無密碼 (Open)</option>
          </select>
          <input type="text" id="blBcast" placeholder="廣播 IP (留空自動用 Wi-Fi .255)">
        </div>
        <div class="row">
          <button class="warn" onclick="sendBroadlinkSetup()">📡 送出 Broadlink 免雲端配網封包</button>
        </div>
        <div id="blMsg" class="status-line"></div>
      </div>

      <div class="card">
        <h2>2. 掃描內網 Broadlink 設備（已連上路由器後）</h2>
        <div class="row">
          <input type="text" id="blIpInput" placeholder="留空自動掃描內網，或輸入指定 IP (如 192.168.20.50)">
          <button onclick="blDiscover()">🔍 掃描 Broadlink</button>
        </div>
        <div id="blDevTabs" class="row" style="display:none;margin-bottom:8px;"></div>
        <div id="blDevInfo" class="kv">
          <div class="k">狀態</div><div class="v">尚未掃描（設備連上路由器後，按上方「掃描 Broadlink」）</div>
        </div>
      </div>

      <div class="card">
        <h2>3. 建立新遙控器（套用標準模板 / 自訂新增按鍵）</h2>
        <div class="row">
          <select id="tplType" style="background:#0f172a;color:var(--text);border:1px solid var(--border);border-radius:8px;padding:8px;font-size:0.9rem;flex:1;">
            <option value="light">💡 吸頂燈 / 燈具遙控器 (8 鍵)</option>
            <option value="fan">🌀 電風扇 / 吊扇燈遙控器 (7 鍵)</option>
            <option value="ac">❄️ 冷氣機常用遙控器 (8 鍵)</option>
            <option value="tv">📺 電視 / 機上盒遙控器 (11 鍵)</option>
            <option value="gate">🚪 鐵捲門 / RF 開關遙控器 (4 鍵)</option>
            <option value="empty">➕ 空白自訂遙控器</option>
          </select>
          <input type="text" id="newRemoteName" placeholder="新遙控器名稱 (如：主臥吸頂燈)">
          <button class="ok" onclick="createRemoteFromTemplate()">➕ 建立遙控器</button>
        </div>
        <div class="row" style="border-top:1px solid var(--border);padding-top:10px;margin-top:4px;">
          <select id="btnIcon" style="background:#0f172a;color:var(--text);border:1px solid var(--border);border-radius:8px;padding:8px;font-size:0.9rem;">
            <option value="⚡">⚡ 電源</option>
            <option value="💡">💡 燈光</option>
            <option value="🔆">🔆 亮+</option>
            <option value="🔅">🔅 亮-</option>
            <option value="❄️">❄️ 冷氣</option>
            <option value="🌀">🌀 風扇</option>
            <option value="🔼">🔼 上/加</option>
            <option value="🔽">🔽 下/減</option>
            <option value="⏹️">⏹️ 停止</option>
            <option value="🔊">🔊 音量+</option>
            <option value="🔇">🔇 靜音</option>
            <option value="📺">📺 電視</option>
          </select>
          <input type="text" id="btnLabel" placeholder="或額外新增自訂按鍵名稱...">
          <button class="sec" onclick="addCustomSlot()">➕ 加入按鍵格</button>
        </div>
        <div class="row">
          <button class="danger" id="btnLearnCancel" onclick="cancelBlLearn()" disabled>✖ 取消學碼 (ESC)</button>
          <span id="blLearnStatus" class="status-line" style="color:var(--accent);margin-top:0;">提示：直接在右側遙控器點任何未學碼按鍵的「IR」或「RF」即可開始學碼！</span>
        </div>
      </div>

      <div class="card">
        <h2>3.5 開源遙控器碼庫下載 (SmartIR：類型 → 品牌 → 型號)</h2>
        <div class="row">
          <select id="sirType" onchange="loadSirBrands()" style="background:#0f172a;color:var(--text);border:1px solid var(--border);border-radius:8px;padding:8px;font-size:0.88rem;flex:1;">
            <option value="">-- 1. 選擇設備類型 --</option>
            <option value="climate">❄️ 冷氣 (Climate)</option>
            <option value="media_player">📺 電視 / 媒體播放器 (Media Player)</option>
            <option value="fan">🌀 電風扇 (Fan)</option>
            <option value="light">💡 燈具 (Light)</option>
          </select>
        </div>
        <div class="row">
          <select id="sirBrand" onchange="loadSirModels()" style="background:#0f172a;color:var(--text);border:1px solid var(--border);border-radius:8px;padding:8px;font-size:0.88rem;flex:1;">
            <option value="">-- 2. 選擇品牌 --</option>
          </select>
        </div>
        <div class="row">
          <select id="sirModel" style="background:#0f172a;color:var(--text);border:1px solid var(--border);border-radius:8px;padding:8px;font-size:0.88rem;flex:1;">
            <option value="">-- 3. 選擇型號 (Code) --</option>
          </select>
          <button class="ok" onclick="downloadSirRemote()">📥 下載並載入遙控器</button>
        </div>
        <div id="sirStatus" class="status-line"></div>
      </div>
    </div>

    <div style="display:flex;flex-direction:column;gap:16px;">
      <div class="card">
        <h2>4. 我的遙控器面板（點按鍵發射測試；未學碼可直接點 IR / RF 學碼）</h2>
        <div id="remoteTabs" class="row" style="margin-bottom:10px;"></div>
        <div class="row">
          <input type="text" id="remoteName" value="我的遙控器" placeholder="遙控器名稱" onchange="renameCurrentRemote()">
          <button class="danger" onclick="deleteCurrentRemote()">🗑️ 刪除此遙控器</button>
        </div>
        <div id="remoteGrid" style="display:grid;grid-template-columns:repeat(auto-fill,minmax(125px,1fr));gap:10px;background:#0b1220;padding:16px;border-radius:16px;border:2px solid var(--border);min-height:160px;">
        </div>
        <div id="blSendStatus" class="status-line"></div>
      </div>

      <div class="card">
        <h2>5. 匯出 Home Assistant YAML</h2>
        <div class="row">
          <input type="text" id="haRemoteEntity" value="remote.rm4_pro" placeholder="HA 裡的 Broadlink 實體名稱 (如 remote.rm4_pro)" oninput="renderBlYaml()">
          <select id="blYamlMode" onchange="renderBlYaml()" style="background:#0f172a;color:var(--text);border:1px solid var(--border);border-radius:8px;padding:8px;font-size:0.85rem;">
            <option value="card">HA 儀表板遙控器卡片 YAML</option>
            <option value="scripts">HA scripts.yaml 腳本</option>
          </select>
          <button class="sec" onclick="copyBlYaml()">📋 複製 YAML</button>
        </div>
        <pre id="blHaYaml"># 請先學習至少一個按鍵...</pre>
        <div class="note">
          <b>💡 如何放進 Home Assistant？</b><br>
          1. 在 HA「設定 → 裝置與服務 → 新增整合」搜尋 <b>Broadlink</b>，輸入上方的 Broadlink IP 完成接入。<br>
          2. 複製這份 <b>儀表板卡片 YAML</b>，到 HA 儀表板「新增卡片 → 手動 (Manual)」貼上，立刻擁有一模一樣的遙控器！
        </div>
      </div>
    </div>
  </div>
</div>

<script>
let allDevs = [];
let currentDev = null;
let audioOn = false;
let secretShown = false;

async function api(path, body = null) {
  const opt = body ? { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body) } : {};
  const res = await fetch(path, opt);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || '請求失敗');
  return data;
}

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

function renderTabs() {
  const box = document.getElementById('devTabs');
  if (!allDevs.length) { box.style.display = 'none'; box.innerHTML = ''; return; }
  box.style.display = 'flex';
  box.innerHTML = `<span style="font-size:0.85rem;color:var(--muted);">找到 ${allDevs.length} 台：</span>` +
    allDevs.map((d, idx) => {
      const active = currentDev && currentDev.did === d.did;
      return `<button class="${active ? 'ok' : 'sec'}" style="padding:5px 10px;font-size:0.82rem;" onclick="pickDev(${idx})">📷 ${d.ip} (${d.did.slice(-6)})</button>`;
    }).join('');
}

async function pickDev(idx) {
  const d = allDevs[idx];
  if (!d) return;
  try {
    await stopStream();
    await api('/api/select', { did: d.did });
    renderDev(d);
    renderTabs();
  } catch (e) {
    alert(e.message);
  }
}

function renderDev(d) {
  currentDev = d;
  const mac = d.mac_info || {};
  const isAp = !!mac.is_ap_mode;
  const apMac = mac.arp_mac || mac.wifi_bssid || '無法讀取';
  const staMac = mac.predicted_sta_mac || '無法預判';
  const actualMac = mac.arp_mac || '跨網段無法透過 ARP 讀取（請看路由器）';
  const caps = [d.mic ? '麥克風收音' : '無麥克風', d.sdcard ? '記憶卡' : '', d.ircut ? '夜視IR' : ''].filter(Boolean).join(' / ');
  const secVal = secretShown ? d.secret : '•••••••••••• (點擊顯示)';
  const macRows = isAp
    ? `<div class="k">AP MAC</div><div class="v">${apMac}</div>
       <div class="k">預判 STA MAC</div><div class="v" style="color:#38bdf8;font-weight:700;">${staMac} <button class="sec" style="padding:2px 8px;font-size:0.75rem;" onclick="navigator.clipboard.writeText('${staMac}')">複製</button></div>`
    : `<div class="k">目前實際 MAC</div><div class="v" style="color:#22c55e;font-weight:700;">${actualMac} ${mac.arp_mac ? `<button class="sec" style="padding:2px 8px;font-size:0.75rem;" onclick="navigator.clipboard.writeText('${actualMac}')">複製</button>` : ''}</div>`;

  document.getElementById('devInfo').innerHTML = `
    <div class="k">IP : Port</div><div class="v">${d.ip}:${d.port}</div>
    <div class="k">DID (帳號)</div><div class="v">${d.did}</div>
    <div class="k">韌體版本</div><div class="v">${d.fw}</div>
    <div class="k">硬體能力</div><div class="v">${caps}</div>
    ${macRows}
    <div class="k">Secret (密碼)</div><div class="v"><span style="cursor:pointer;text-decoration:underline;" onclick="secretShown=!secretShown;renderDev(currentDev)">${secVal}</span></div>
  `;

  const yamlDevs = allDevs.length ? allDevs : [d];
  const prekeyVal = window._a9Prekey || '<填入 A9_PREKEY>';
  document.getElementById('haYaml').textContent =
`log_level: info
cameras:
` + yamlDevs.map(item =>
`  - name: a9_${item.did.slice(-6).toLowerCase()}
    host: ${item.ip}
    port: 20190
    bootstrap_prefix: "${prekeyVal}"
    user: "${item.did}"
    lan_password: "${item.secret}"`).join('\n');
}

async function discover() {
  const ip = document.getElementById('ipInput').value.trim();
  localStorage.setItem('a9_last_ip_filter', ip);
  document.getElementById('devInfo').innerHTML = '<div class="k">狀態</div><div class="v">正在掃描偵測中...</div>';
  try {
    const res = await api('/api/discover', { ip: ip || null });
    window._a9Prekey = res.prekey || '';
    allDevs = res.devices || [res];
    renderDev(allDevs[0]);
    renderTabs();
  } catch (e) {
    allDevs = [];
    renderTabs();
    document.getElementById('devInfo').innerHTML = `<div class="k">錯誤</div><div class="v" style="color:#ef4444;">${e.message}</div>`;
  }
}

async function startStream() {
  try {
    await api('/api/stream/start', { audio: audioOn });
    const img = document.getElementById('videoImg');
    img.src = '/stream.mjpg?t=' + Date.now();
    img.style.display = 'block';
    document.getElementById('videoPlaceholder').style.display = 'none';
    document.getElementById('btnStart').disabled = true;
    document.getElementById('btnStop').disabled = false;
    document.getElementById('btnAudio').disabled = false;
    if (audioOn) startAudioPlayer();
  } catch (e) {
    alert(e.message);
  }
}

async function stopStream() {
  stopAudioPlayer();
  await api('/api/stream/stop', {});
  const img = document.getElementById('videoImg');
  img.src = '';
  img.style.display = 'none';
  document.getElementById('videoPlaceholder').style.display = 'block';
  document.getElementById('btnStart').disabled = false;
  document.getElementById('btnStop').disabled = true;
  document.getElementById('btnAudio').disabled = true;
}

function startAudioPlayer() {
  const a = document.getElementById('audioPlayer');
  a.src = '/audio.wav?t=' + Date.now();
  a.play().catch(()=>{});
}

function stopAudioPlayer() {
  const a = document.getElementById('audioPlayer');
  a.pause();
  a.src = '';
}

async function toggleAudio() {
  audioOn = !audioOn;
  await api('/api/stream/audio', { enable: audioOn });
  const btn = document.getElementById('btnAudio');
  btn.textContent = audioOn ? '🔊 聲音：開啟' : '🔇 聲音：關閉';
  btn.className = audioOn ? 'ok' : 'sec';
  if (audioOn) startAudioPlayer(); else stopAudioPlayer();
}

async function setIr(mode) {
  try { await api('/api/ir', { mode }); } catch(e) {}
}

async function setWifi() {
  const ssid = document.getElementById('ssid').value.trim();
  const password = document.getElementById('wifiPwd').value;
  if (!ssid) return alert('請輸入 Wi-Fi SSID');
  if (!confirm(`確定要將攝影機切換至「${ssid}」？\n(寫入後會自動關閉串流並斷開目前熱點)`)) return;
  document.getElementById('wifiMsg').textContent = '正在寫入 Wi-Fi 設定...';
  try {
    await stopStream();
    const res = await api('/api/wifi', { ssid, password });
    document.getElementById('wifiMsg').textContent = res.message;
  } catch (e) {
    document.getElementById('wifiMsg').textContent = '失敗：' + e.message;
  }
}

async function copyYaml() {
  navigator.clipboard.writeText(document.getElementById('haYaml').textContent);
  alert('已複製 YAML 設定！');
}

async function saveA9Prekey() {
  const val = document.getElementById('a9PrekeyInput').value.trim();
  if (!val) return alert('請先貼上 A9_PREKEY');
  try {
    const res = await api('/api/a9/prekey', { prekey: val });
    document.getElementById('a9PrekeyMsg').textContent = res.message;
    document.getElementById('a9PrekeyInput').value = '';
  } catch (e) {
    document.getElementById('a9PrekeyMsg').textContent = '失敗：' + e.message;
  }
}

let savedWifis = [];
async function loadWifiProfiles() {
  try {
    const res = await api('/api/wifi-profiles');
    savedWifis = res.profiles || [];
    const sel = document.getElementById('savedWifiSelect');
    sel.innerHTML = '<option value="">-- 從電腦已儲存的 Wi-Fi 帶入 (' + savedWifis.length + ' 組) --</option>';
    savedWifis.forEach((p, idx) => {
      const opt = document.createElement('option');
      opt.value = idx;
      opt.textContent = p.ssid + (p.password ? ' (含密碼)' : ' (無密碼)');
      sel.appendChild(opt);
    });
    const blSel = document.getElementById('blSavedWifiSelect');
    if (blSel) {
      blSel.innerHTML = '<option value="">-- 從電腦已儲存的 Wi-Fi 帶入 (' + savedWifis.length + ' 組) --</option>';
      savedWifis.forEach((p, idx) => {
        const opt = document.createElement('option');
        opt.value = idx;
        opt.textContent = p.ssid + (p.password ? ' (含密碼)' : ' (無密碼)');
        blSel.appendChild(opt);
      });
    }
  } catch (e) {}
}

function pickSavedWifi() {
  const idx = document.getElementById('savedWifiSelect').value;
  if (idx === '') return;
  const p = savedWifis[parseInt(idx, 10)];
  if (!p) return;
  document.getElementById('ssid').value = p.ssid;
  document.getElementById('wifiPwd').value = p.password || '';
}

function togglePwd() {
  const el = document.getElementById('wifiPwd');
  el.type = (el.type === 'password') ? 'text' : 'password';
}

function switchTab(name) {
  document.getElementById('tab-a9').style.display = (name === 'a9') ? 'grid' : 'none';
  document.getElementById('tab-broadlink').style.display = (name === 'broadlink') ? 'grid' : 'none';
  document.getElementById('tabBtn-a9').className = 'tab-btn' + (name === 'a9' ? ' active' : '');
  document.getElementById('tabBtn-broadlink').className = 'tab-btn' + (name === 'broadlink' ? ' active' : '');
  if (name === 'broadlink') loadWifiNic();
}

function pickBlSavedWifi() {
  const idx = document.getElementById('blSavedWifiSelect').value;
  if (idx === '') return;
  const p = savedWifis[parseInt(idx, 10)];
  if (!p) return;
  document.getElementById('blSsid').value = p.ssid;
  document.getElementById('blPwd').value = p.password || '';
}

function toggleBlPwd() {
  const el = document.getElementById('blPwd');
  el.type = (el.type === 'password') ? 'text' : 'password';
}

async function loadWifiNic() {
  try {
    const info = await api('/api/wifi-nic');
    const isBl = info.ssid && info.ssid.toLowerCase().includes('broadlink');
    const tip = isBl
      ? `<div style="grid-column:1/-1;margin-top:6px;color:#86efac;font-weight:700;">✅ 已連上 Broadlink AP 熱點，請在下方選擇家裡 Wi-Fi 並送出配網！</div>`
      : `<div style="grid-column:1/-1;margin-top:6px;color:#fbbf24;font-weight:700;">⚠️ 請先將電腦 Wi-Fi 連上「BroadLink_WiFi_Device」熱點，再按一次「重新整理 Wi-Fi 網卡狀態」！</div>`;
    document.getElementById('blNicInfo').innerHTML = `
      <div class="k">目前 Wi-Fi SSID</div><div class="v" style="color:${isBl ? '#22c55e' : '#f59e0b'};font-weight:700;">${info.ssid || '未連線'}</div>
      <div class="k">Wi-Fi 網卡 IP</div><div class="v">${info.ip || '未取得'}</div>
      <div class="k">目標廣播位址</div><div class="v">${info.broadcast || '255.255.255.255'}</div>
      ${tip}
    `;
    if (info.broadcast && !document.getElementById('blBcast').value) {
      document.getElementById('blBcast').placeholder = '自動：' + info.broadcast;
    }
  } catch (e) {}
}

async function sendBroadlinkSetup() {
  const ssid = document.getElementById('blSsid').value.trim();
  const password = document.getElementById('blPwd').value;
  const security_mode = parseInt(document.getElementById('blSecMode').value, 10);
  const broadcast = document.getElementById('blBcast').value.trim();
  if (!ssid) return alert('請輸入目標 Wi-Fi SSID');
  document.getElementById('blMsg').textContent = '正在透過 Wi-Fi 網卡送出 Broadlink 配網封包...';
  try {
    const res = await api('/api/broadlink/setup', { ssid, password, security_mode, broadcast: broadcast || null });
    document.getElementById('blMsg').textContent = res.message;
  } catch (e) {
    document.getElementById('blMsg').textContent = '失敗：' + e.message;
  }
}

const REMOTE_TEMPLATES = {
  light: {
    name: '吸頂燈遙控器',
    buttons: [
      { icon:'💡', label:'開燈' }, { icon:'🌙', label:'關燈' },
      { icon:'🔆', label:'亮度 +' }, { icon:'🔅', label:'亮度 -' },
      { icon:'⚪', label:'白光' }, { icon:'🟡', label:'黃光' },
      { icon:'🌃', label:'小夜燈' }, { icon:'⏲️', label:'定時' }
    ]
  },
  fan: {
    name: '電風扇遙控器',
    buttons: [
      { icon:'⚡', label:'電源' }, { icon:'🔄', label:'擺頭' },
      { icon:'🔼', label:'風速 +' }, { icon:'🔽', label:'風速 -' },
      { icon:'🍃', label:'自然風' }, { icon:'⏲️', label:'定時' },
      { icon:'💡', label:'風扇燈' }
    ]
  },
  ac: {
    name: '冷氣遙控器',
    buttons: [
      { icon:'⏹️', label:'關機' }, { icon:'❄️', label:'冷氣 24°C' },
      { icon:'❄️', label:'冷氣 26°C' }, { icon:'❄️', label:'冷氣 28°C' },
      { icon:'💧', label:'除濕' }, { icon:'🌀', label:'送風' },
      { icon:'💨', label:'風速切換' }, { icon:'↕️', label:'風向擺葉' }
    ]
  },
  tv: {
    name: '電視遙控器',
    buttons: [
      { icon:'⚡', label:'電源' }, { icon:'🔇', label:'靜音' },
      { icon:'📺', label:'訊號源' }, { icon:'🔊', label:'音量 +' },
      { icon:'🔉', label:'音量 -' }, { icon:'🔼', label:'頻道 +' },
      { icon:'🔽', label:'頻道 -' }, { icon:'⬆️', label:'上' },
      { icon:'⬇️', label:'下' }, { icon:'⬅️', label:'左' },
      { icon:'➡️', label:'右' }, { icon:'⏺️', label:'確定' },
      { icon:'↩️', label:'返回' }, { icon:'🏠', label:'首頁' }
    ]
  },
  gate: {
    name: '鐵捲門遙控器',
    buttons: [
      { icon:'🔼', label:'開 / 上' }, { icon:'⏹️', label:'停止' },
      { icon:'🔽', label:'關 / 下' }, { icon:'🔒', label:'鎖定' }
    ]
  },
  empty: { name: '自訂遙控器', buttons: [] }
};

let blDevs = [];
let currentBlDev = null;
let remotes = JSON.parse(localStorage.getItem('bl_remotes_v2') || '[]');
if (!remotes.length) {
  remotes = [{
    id: 'rem_default',
    name: '吸頂燈遙控器',
    buttons: REMOTE_TEMPLATES.light.buttons.map((b, i) => ({
      id: 'b_' + i, icon: b.icon, label: b.label, mode: null, code: null, freq: null
    }))
  }];
}
let activeRemoteId = localStorage.getItem('bl_active_remote') || remotes[0].id;

function getCurRemote() {
  return remotes.find(r => r.id === activeRemoteId) || remotes[0];
}

function saveRemotes() {
  localStorage.setItem('bl_remotes_v2', JSON.stringify(remotes));
  localStorage.setItem('bl_active_remote', activeRemoteId);
  renderRemoteTabs();
  renderRemoteGrid();
  renderBlYaml();
}

function createRemoteFromTemplate() {
  const t = document.getElementById('tplType').value;
  const tpl = REMOTE_TEMPLATES[t] || REMOTE_TEMPLATES.empty;
  const customName = document.getElementById('newRemoteName').value.trim();
  const id = 'rem_' + Date.now();
  remotes.push({
    id,
    name: customName || tpl.name,
    buttons: tpl.buttons.map((b, i) => ({
      id: 'b_' + Date.now() + '_' + i, icon: b.icon, label: b.label, mode: null, code: null, freq: null
    }))
  });
  activeRemoteId = id;
  document.getElementById('newRemoteName').value = '';
  saveRemotes();
}

function switchRemote(id) {
  activeRemoteId = id;
  saveRemotes();
}

function renameCurrentRemote() {
  const r = getCurRemote();
  if (!r) return;
  r.name = document.getElementById('remoteName').value.trim() || r.name;
  saveRemotes();
}

function deleteCurrentRemote() {
  if (remotes.length <= 1) return alert('至少保留一組遙控器（可先清空或改用別的模板）');
  const r = getCurRemote();
  if (!confirm(`確定刪除遙控器「${r.name}」？`)) return;
  remotes = remotes.filter(x => x.id !== r.id);
  activeRemoteId = remotes[0].id;
  saveRemotes();
}

function addCustomSlot() {
  const label = document.getElementById('btnLabel').value.trim();
  if (!label) return alert('請輸入按鍵名稱');
  const icon = document.getElementById('btnIcon').value;
  const r = getCurRemote();
  r.buttons.push({ id: 'b_' + Date.now(), icon, label, mode: null, code: null, freq: null });
  document.getElementById('btnLabel').value = '';
  saveRemotes();
}

function renderRemoteTabs() {
  const box = document.getElementById('remoteTabs');
  const cur = getCurRemote();
  document.getElementById('remoteName').value = cur ? cur.name : '';
  box.innerHTML = remotes.map(r => {
    const learned = r.buttons.filter(b => !!b.code).length;
    const isAct = cur && cur.id === r.id;
    return `<button class="${isAct ? 'ok' : 'sec'}" style="padding:5px 10px;font-size:0.82rem;" onclick="switchRemote('${r.id}')">🎛️ ${r.name} (${learned}/${r.buttons.length})</button>`;
  }).join('');
}

function renderBlTabs() {
  const box = document.getElementById('blDevTabs');
  if (!blDevs.length) { box.style.display = 'none'; box.innerHTML = ''; return; }
  box.style.display = 'flex';
  box.innerHTML = `<span style="font-size:0.85rem;color:var(--muted);">找到 ${blDevs.length} 台：</span>` +
    blDevs.map((d, i) => {
      const active = currentBlDev && currentBlDev.ip === d.ip;
      return `<button class="${active ? 'ok' : 'sec'}" style="padding:5px 10px;font-size:0.82rem;" onclick="pickBlDev(${i})">🔌 ${d.model} (${d.ip})</button>`;
    }).join('');
}

function pickBlDev(i) {
  currentBlDev = blDevs[i];
  renderBlDev(currentBlDev);
  renderBlTabs();
}

function renderBlDev(d) {
  const authTxt = d.authed ? '<span style="color:#22c55e;">✅ 已認證（未鎖定，可本地學碼/發射）</span>' : `<span style="color:#ef4444;">❌ 認證失敗：${d.error || '可能已被雲端鎖定'}</span>`;
  document.getElementById('blDevInfo').innerHTML = `
    <div class="k">型號 / 名稱</div><div class="v">${d.model} (${d.devtype})</div>
    <div class="k">IP 位址</div><div class="v">${d.ip}</div>
    <div class="k">MAC 位址</div><div class="v">${d.mac}</div>
    <div class="k">本地控制</div><div class="v">${authTxt}</div>
  `;
}

async function blDiscover() {
  const ip = document.getElementById('blIpInput').value.trim();
  localStorage.setItem('bl_last_ip', ip);
  document.getElementById('blDevInfo').innerHTML = '<div class="k">狀態</div><div class="v">正在掃描 Broadlink 設備...</div>';
  try {
    const res = await api('/api/broadlink/discover', { ip: ip || null });
    blDevs = res.devices || [];
    currentBlDev = blDevs[0] || null;
    if (currentBlDev) renderBlDev(currentBlDev);
    renderBlTabs();
  } catch (e) {
    blDevs = []; currentBlDev = null; renderBlTabs();
    document.getElementById('blDevInfo').innerHTML = `<div class="k">錯誤</div><div class="v" style="color:#ef4444;">${e.message}</div>`;
  }
}

let blLearning = false;
let blLearnAbort = null;

async function cancelBlLearn() {
  if (!blLearning) return;
  document.getElementById('blLearnStatus').textContent = '⏹ 正在取消學碼...';
  try { await api('/api/broadlink/learn-cancel', {}); } catch (e) {}
  if (blLearnAbort) blLearnAbort.abort();
}

document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && blLearning) cancelBlLearn();
});

async function learnSlot(idx, mode, ev) {
  if (ev) ev.stopPropagation();
  if (!currentBlDev) return alert('請先在左側「2. 掃描內網 Broadlink 設備」找到設備！');
  const cur = getCurRemote();
  const btn = cur.buttons[idx];
  if (!btn) return;
  const st = document.getElementById('blLearnStatus');
  blLearning = true;
  blLearnAbort = new AbortController();
  document.getElementById('btnLearnCancel').disabled = false;
  st.textContent = mode === 'ir'
    ? `🔴 正在學習「${btn.icon} ${btn.label}」(IR)... 請對準 Broadlink 按實體遙控器（按 ESC 或點取消可中斷）`
    : `🟡 正在學習「${btn.icon} ${btn.label}」(RF)... 請長按實體遙控器 2~3 秒再短按一次（按 ESC 可中斷）`;
  try {
    const r = await fetch(mode === 'ir' ? '/api/broadlink/learn-ir' : '/api/broadlink/learn-rf', {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ ip: currentBlDev.ip }),
      signal: blLearnAbort.signal,
    });
    const res = await r.json();
    if (!r.ok) throw new Error(res.error || '學碼失敗');
    btn.mode = mode.toUpperCase();
    btn.code = res.code;
    btn.freq = res.freq || null;
    saveRemotes();
    st.textContent = `✅ 「${btn.icon} ${btn.label}」學碼成功！現在可以直接點按它發射測試。`;
  } catch (e) {
    st.textContent = (e.name === 'AbortError') ? '⏹ 已取消學碼。' : ('❌ 學碼失敗：' + e.message);
  } finally {
    blLearning = false;
    blLearnAbort = null;
    document.getElementById('btnLearnCancel').disabled = true;
  }
}

async function blSend(idx) {
  const cur = getCurRemote();
  const btn = cur.buttons[idx];
  if (!btn || !btn.code) return;
  if (!currentBlDev) return alert('請先掃描並選取一台 Broadlink 設備才能發射測試');
  document.getElementById('blSendStatus').textContent = `正在發射「${btn.icon} ${btn.label}」...`;
  try {
    await api('/api/broadlink/send', { ip: currentBlDev.ip, code: btn.code });
    document.getElementById('blSendStatus').textContent = `✅ 已成功發射「${btn.icon} ${btn.label}」(${btn.mode})`;
  } catch (e) {
    document.getElementById('blSendStatus').textContent = '❌ 發射失敗：' + e.message;
  }
}

function delBlBtn(idx, ev) {
  ev.stopPropagation();
  getCurRemote().buttons.splice(idx, 1);
  saveRemotes();
}

function renderRemoteGrid() {
  const g = document.getElementById('remoteGrid');
  const cur = getCurRemote();
  if (!cur || !cur.buttons.length) {
    g.innerHTML = '<span style="color:#64748b;grid-column:1/-1;text-align:center;align-self:center;">此遙控器尚無按鍵，請從左側套用模板或加入按鍵格！</span>';
    return;
  }
  g.innerHTML = cur.buttons.map((b, i) => {
    const learned = !!b.code;
    const border = learned ? '2px solid #22c55e' : '1px dashed #475569';
    const bg = learned ? '#1e293b' : '#0f172a';
    const sub = learned
      ? `<div style="font-size:0.7rem;color:#86efac;margin-top:3px;">${b.mode}${b.freq ? ' ' + b.freq : ''} · 點擊發射</div>
         <div style="margin-top:5px;display:flex;gap:4px;justify-content:center;">
           <button class="sec" style="padding:2px 6px;font-size:0.68rem;" onclick="learnSlot(${i},'ir',event)">重學IR</button>
           <button class="sec" style="padding:2px 6px;font-size:0.68rem;" onclick="learnSlot(${i},'rf',event)">重學RF</button>
         </div>`
      : `<div style="font-size:0.7rem;color:#94a3b8;margin-top:3px;">尚未學碼</div>
         <div style="margin-top:5px;display:flex;gap:4px;justify-content:center;">
           <button class="ok" style="padding:3px 8px;font-size:0.72rem;" onclick="learnSlot(${i},'ir',event)">學 IR</button>
           <button class="warn" style="padding:3px 8px;font-size:0.72rem;" onclick="learnSlot(${i},'rf',event)">學 RF</button>
         </div>`;
    return `
      <div onclick="${learned ? `blSend(${i})` : ''}" style="background:${bg};border:${border};border-radius:12px;padding:12px 8px;text-align:center;cursor:${learned ? 'pointer' : 'default'};position:relative;user-select:none;">
        <span onclick="delBlBtn(${i}, event)" style="position:absolute;top:4px;right:7px;font-size:0.75rem;color:#64748b;cursor:pointer;" title="刪除">✕</span>
        <div style="font-size:1.5rem;margin-bottom:2px;">${b.icon}</div>
        <div style="font-size:0.88rem;font-weight:600;">${b.label}</div>
        ${sub}
      </div>`;
  }).join('');
}

function renderBlYaml() {
  const pre = document.getElementById('blHaYaml');
  const cur = getCurRemote();
  const readyBtns = cur ? cur.buttons.filter(b => !!b.code) : [];
  if (!readyBtns.length) { pre.textContent = '# 請先為目前遙控器學習至少一個按鍵（或從 SmartIR 下載）...'; return; }
  const entity = document.getElementById('haRemoteEntity').value.trim() || 'remote.rm4_pro';
  const mode = document.getElementById('blYamlMode').value;
  const title = cur.name || '自訂遙控器';
  if (mode === 'card') {
    pre.textContent =
`type: vertical-stack
cards:
  - type: markdown
    content: "## 🎛️ ${title}"
  - type: grid
    columns: 3
    square: false
    cards:
` + readyBtns.map(b =>
`      - type: button
        name: "${b.icon} ${b.label}"
        tap_action:
          action: call-service
          service: remote.send_command
          target:
            entity_id: ${entity}
          data:
            command: "${b.code}"`).join('\n');
  } else {
    pre.textContent = readyBtns.map((b, i) =>
`bl_cmd_${i + 1}:
  alias: "${title} - ${b.label}"
  sequence:
    - action: remote.send_command
      target:
        entity_id: ${entity}
      data:
        command: "${b.code}"`).join('\n');
  }
}

function copyBlYaml() {
  navigator.clipboard.writeText(document.getElementById('blHaYaml').textContent);
  alert('已複製 Broadlink HA YAML！');
}

let sirCatalog = {};
async function loadSirBrands() {
  const t = document.getElementById('sirType').value;
  const bSel = document.getElementById('sirBrand');
  const mSel = document.getElementById('sirModel');
  bSel.innerHTML = '<option value="">載入品牌清單中...</option>';
  mSel.innerHTML = '<option value="">-- 3. 選擇型號 (Code) --</option>';
  if (!t) { bSel.innerHTML = '<option value="">-- 2. 選擇品牌 --</option>'; return; }
  try {
    const res = await api('/api/smartir/catalog?type=' + encodeURIComponent(t));
    sirCatalog = res.brands || {};
    const names = Object.keys(sirCatalog).sort((a, b) => a.localeCompare(b));
    bSel.innerHTML = `<option value="">-- 2. 全部品牌 (共 ${names.length} 個，可不選直接挑型號) --</option>`;
    names.forEach(n => {
      const opt = document.createElement('option');
      opt.value = n;
      opt.textContent = `${n} (${sirCatalog[n].length})`;
      bSel.appendChild(opt);
    });
    loadSirModels();
  } catch (e) {
    document.getElementById('sirStatus').textContent = '載入失敗：' + e.message;
  }
}

function loadSirModels() {
  const b = document.getElementById('sirBrand').value;
  const mSel = document.getElementById('sirModel');
  const names = b && sirCatalog[b] ? [b] : Object.keys(sirCatalog).sort((a, b2) => a.localeCompare(b2));
  let total = 0;
  names.forEach(n => { total += (sirCatalog[n] || []).length; });
  mSel.innerHTML = `<option value="">-- 3. 選擇型號 (共 ${total} 組) --</option>`;
  names.forEach(n => {
    (sirCatalog[n] || []).forEach(item => {
      const opt = document.createElement('option');
      opt.value = item.code;
      opt.textContent = b ? `[${item.code}] ${item.models}` : `${n} [${item.code}] ${item.models}`;
      mSel.appendChild(opt);
    });
  });
}

async function downloadSirRemote() {
  const t = document.getElementById('sirType').value;
  const code = document.getElementById('sirModel').value;
  if (!t || !code) return alert('請先依序選擇類型、品牌與型號');
  const st = document.getElementById('sirStatus');
  st.textContent = '正在從 SmartIR 下載遙控器碼庫...';
  try {
    const res = await api('/api/smartir/load', { type: t, code });
    const id = 'rem_' + Date.now();
    remotes.push({
      id,
      name: `${res.manufacturer} (${res.code})`,
      buttons: res.buttons || []
    });
    activeRemoteId = id;
    saveRemotes();
    st.textContent = `✅ 已建立遙控器「${res.manufacturer} (${res.code})」共 ${(res.buttons || []).length} 個按鍵！`;
  } catch (e) {
    st.textContent = '❌ 下載失敗：' + e.message;
  }
}

const savedBlIp = localStorage.getItem('bl_last_ip');
if (savedBlIp !== null) document.getElementById('blIpInput').value = savedBlIp;
saveRemotes();

loadWifiProfiles();
const savedFilter = localStorage.getItem('a9_last_ip_filter');
if (savedFilter !== null) document.getElementById('ipInput').value = savedFilter;

setInterval(async () => {
  try {
    const st = await api('/api/status');
    const b = document.getElementById('streamBadge');
    if (st.connected) { b.textContent = '串流中'; b.className = 'pill on'; }
    else if (st.streaming) { b.textContent = '連線中...'; b.className = 'pill off'; }
    else { b.textContent = '已停止'; b.className = 'pill off'; }
    document.getElementById('streamStatus').textContent = st.last_error ? ('訊息：' + st.last_error) : '';
  } catch(e) {}
}, 1500);
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send_json(self, code: int, obj: dict):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        ln = int(self.headers.get("Content-Length", "0"))
        if ln <= 0:
            return {}
        return json.loads(self.rfile.read(ln).decode("utf-8"))

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/":
            body = HTML_PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/api/status":
            self._send_json(200, {
                "streaming": MGR.streaming,
                "connected": MGR.connected,
                "audio_enabled": MGR.audio_enabled,
                "last_error": MGR.last_error,
            })
            return

        if path == "/api/wifi-profiles":
            self._send_json(200, {"profiles": get_saved_wifi_profiles()})
            return

        if path == "/api/wifi-nic":
            self._send_json(200, get_wifi_nic_info())
            return

        if path == "/api/smartir/catalog":
            qs = parse_qs(urlparse(self.path).query)
            dev_type = (qs.get("type") or [""])[0]
            try:
                brands = fetch_smartir_catalog(dev_type)
                self._send_json(200, {"brands": brands})
            except Exception as exc:
                self._send_json(400, {"error": str(exc)})
            return

        if path == "/stream.mjpg":
            self.send_response(200)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            last_seq = 0
            try:
                while MGR.streaming:
                    with MGR.cond:
                        MGR.cond.wait_for(lambda: not MGR.streaming or MGR.frame_seq != last_seq, timeout=1.0)
                        if not MGR.streaming:
                            break
                        if MGR.frame_seq == last_seq or not MGR.latest_jpeg:
                            continue
                        jpg = MGR.latest_jpeg
                        last_seq = MGR.frame_seq
                    part = (
                        b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                        + str(len(jpg)).encode()
                        + b"\r\n\r\n"
                        + jpg
                        + b"\r\n"
                    )
                    self.wfile.write(part)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            return

        if path == "/audio.wav":
            self.send_response(200)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Type", "audio/wav")
            self.end_headers()
            try:
                self.wfile.write(wav_header_8k_mono())
                self.wfile.flush()
                last_aseq = MGR.audio_seq
                while MGR.streaming and MGR.audio_enabled:
                    with MGR.audio_cond:
                        MGR.audio_cond.wait_for(
                            lambda: not MGR.streaming or not MGR.audio_enabled or MGR.audio_seq > last_aseq,
                            timeout=1.0,
                        )
                        if not MGR.streaming or not MGR.audio_enabled:
                            break
                        chunks = [pcm for s, pcm in MGR.audio_chunks if s > last_aseq]
                        if chunks:
                            last_aseq = MGR.audio_seq
                    for pcm in chunks:
                        self.wfile.write(pcm)
                    if chunks:
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            return

        self.send_error(404)

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            body = self._read_json()
            if path == "/api/discover":
                info = MGR.discover_camera(body.get("ip"))
                self._send_json(200, info)
            elif path == "/api/select":
                info = MGR.select_device(body.get("did", ""))
                self._send_json(200, info)
            elif path == "/api/a9/prekey":
                val = (body.get("prekey") or "").strip()
                if not val:
                    raise RuntimeError("A9_PREKEY 不可為空")
                os.environ["A9_PREKEY"] = val
                env_file = os.path.join(BASE_DIR, ".env")
                with open(env_file, "w", encoding="utf-8") as f:
                    f.write(f"A9_PREKEY={val}\n")
                self._send_json(200, {"ok": True, "message": "✅ 已儲存到本機 .env，現在可直接按「🔍 偵測 / 連線」了！"})
            elif path == "/api/stream/start":
                MGR.start_stream(bool(body.get("audio", False)))
                self._send_json(200, {"ok": True})
            elif path == "/api/stream/stop":
                MGR.stop_stream()
                self._send_json(200, {"ok": True})
            elif path == "/api/stream/audio":
                MGR.set_audio(bool(body.get("enable", False)))
                self._send_json(200, {"ok": True})
            elif path == "/api/ir":
                MGR.set_ir_mode(int(body.get("mode", 3)))
                self._send_json(200, {"ok": True})
            elif path == "/api/wifi":
                res = MGR.configure_wifi(body.get("ssid", ""), body.get("password", ""))
                self._send_json(200, res)
            elif path == "/api/broadlink/setup":
                res = broadlink_setup_ap(
                    body.get("ssid", ""),
                    body.get("password", ""),
                    int(body.get("security_mode", 3)),
                    body.get("broadcast"),
                )
                self._send_json(200, res)
            elif path == "/api/broadlink/discover":
                devs = BL_MGR.discover(body.get("ip"))
                self._send_json(200, {"devices": devs})
            elif path == "/api/broadlink/learn-ir":
                code = BL_MGR.learn_ir(body.get("ip", ""))
                self._send_json(200, {"code": code})
            elif path == "/api/broadlink/learn-rf":
                res = BL_MGR.learn_rf(body.get("ip", ""))
                self._send_json(200, res)
            elif path == "/api/broadlink/learn-cancel":
                BL_MGR.cancel_learn.set()
                self._send_json(200, {"ok": True})
            elif path == "/api/broadlink/send":
                BL_MGR.send_code(body.get("ip", ""), body.get("code", ""))
                self._send_json(200, {"ok": True})
            elif path == "/api/smartir/load":
                res = fetch_smartir_remote(body.get("type", ""), body.get("code", ""))
                self._send_json(200, res)
            else:
                self.send_error(404)
        except (Exception, SystemExit) as exc:
            self._send_json(400, {"error": str(exc)})


def main():
    ap = argparse.ArgumentParser(description="Chaotic IoT Toolkit Local Web Manager")
    ap.add_argument("--port", type=int, default=8090)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    url = f"http://127.0.0.1:{args.port}/"
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError:
        print(f"[*] 埠位 {args.port} 已被佔用（工具可能已在背景執行中），直接為您開啟網頁：{url}", flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        return

    print(f"[*] Chaotic IoT Toolkit 已啟動：{url}", flush=True)
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        MGR.stop_stream()
        srv.server_close()


if __name__ == "__main__":
    main()
