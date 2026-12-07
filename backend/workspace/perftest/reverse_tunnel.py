# -*- coding: utf-8 -*-
"""reverse tunnel: Alibaba 127.0.0.1:60090 -> 本机 -> 10.200.84.104:50090 (GPUStack)
本机做中继发起端, 保持进程常驻; ctrl+C 或 kill 即撤销隧道.
"""
import socket
import threading
import time

import paramiko

SSH = ("101.201.72.11", "root", "Gjsl@gjsl2024")
TARGET = ("10.200.84.104", 50090)
REMOTE_PORT = 60090


def relay(chan):
    """把 Alibaba 侧连过来的通道,数据转发到本地可达的 GPUStack"""
    try:
        dst = socket.create_connection(TARGET, timeout=10)
    except Exception:
        chan.close()
        return

    def a2b():
        try:
            while True:
                d = chan.recv(32768)
                if not d:
                    break
                dst.sendall(d)
        except Exception:
            pass
        try:
            dst.shutdown(socket.SHUT_RD)
        except Exception:
            pass

    def b2a():
        try:
            while True:
                d = dst.recv(32768)
                if not d:
                    break
                chan.sendall(d)
        except Exception:
            pass
        try:
            chan.close()
        except Exception:
            pass

    threading.Thread(target=a2b, daemon=True).start()
    threading.Thread(target=b2a, daemon=True).start()


def main():
    while True:
        try:
            cli = paramiko.SSHClient()
            cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            cli.connect(SSH[0], username=SSH[1], password=SSH[2], timeout=20)
            tp = cli.get_transport()
            tp.request_port_forward("127.0.0.1", REMOTE_PORT)
            print(f"[{time.strftime('%F %T')}] 隧道建立: alibaba:127.0.0.1:{REMOTE_PORT} -> {TARGET[0]}:{TARGET[1]}", flush=True)
            while tp.is_active():
                chan = tp.accept(30)
                if chan is not None:
                    relay(chan)
        except Exception as e:
            print(f"[{time.strftime('%F %T')}] 隧道断开({e}), 10s 重连", flush=True)
        finally:
            try:
                cli.close()
            except Exception:
                pass
        time.sleep(10)


if __name__ == "__main__":
    main()
