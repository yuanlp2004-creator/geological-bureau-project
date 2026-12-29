import argparse
import os
import secrets
import socket
import tempfile
import time
from pathlib import Path

from .application import create_app
from .schemas import MotorProfile
from .instance import service_instance


def write_once(path: Path, content: str):
    """Publish complete content atomically without replacing an existing file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.motor-config-', dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            if os.name == 'nt':
                os.rename(name, path)  # Windows rename fails if destination exists.
            else:
                os.link(name, path)
        except FileExistsError:
            pass
    finally:
        Path(name).unlink(missing_ok=True)


def read_published_text(path: Path):
    """Briefly tolerate file sharing denial during concurrent local startup.

    Do not rewrite content or alter permissions. Persistent denial still fails;
    this retry applies only to local file reads, never motor/HTTP commands.
    """
    for attempt in range(26):
        try:
            return path.read_text(encoding="utf-8")
        except PermissionError:
            if attempt == 25:
                raise
            time.sleep(.02)


def load_or_create_key(path: Path):
    if not path.exists():
        write_once(path, secrets.token_urlsafe(32) + '\n')
    key = read_published_text(path).strip()
    if len(key) < 32 or not key.isascii() or any(c.isspace() for c in key):
        raise ValueError("Token file must contain at least 32 non-whitespace ASCII characters")
    return key


def main(argv=None):
    parser = argparse.ArgumentParser(description="独立电机 API；不会修改或启动原项目")
    parser.add_argument("--host", choices=["127.0.0.1", "::1"], default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8790)
    parser.add_argument("--runtime-dir", type=Path, default=Path(__file__).resolve().parents[1] / "runtime")
    parser.add_argument("--token-file", type=Path)
    parser.add_argument("--acquisition-token-file", type=Path)
    parser.add_argument("--profile", type=Path, help="启动时显式连接此 JSON 配置；默认不连接")
    parser.add_argument("--allow-origin", action="append", default=[], help="浏览器跨域访问时填写具体前端来源")
    parser.add_argument("--open-debug", action="store_true", help="服务启动后打开独立电机调试界面")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("port must be 1..65535")
    if any(origin == "*" or not origin.startswith(("http://", "https://", "tauri://")) for origin in args.allow_origin):
        parser.error("Each origin must be an explicit http/https/tauri origin")
    try:
        profile = MotorProfile.model_validate_json(args.profile.read_text(encoding="utf-8-sig")) if args.profile else None
        token_path = (args.token_file or args.runtime_dir / "api-key.txt").resolve()
        key = load_or_create_key(token_path)
        acquisition_key = load_or_create_key(args.acquisition_token_file or args.runtime_dir / 'acquisition-key.txt')
        app = create_app(api_key=key, runtime_dir=args.runtime_dir, profile=profile,
                         allowed_origins=tuple(args.allow_origin), acquisition_key=acquisition_key)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(f"Local token file: {token_path}", flush=True)
    host = '[' + args.host + ']' if ':' in args.host else args.host
    print(f"API docs: http://{host}:{args.port}/docs", flush=True)
    print(f"Motor debug: http://{host}:{args.port}/motor-debug/", flush=True)
    import uvicorn
    # Own the listening port before lifespan can open a configured motor.
    # Otherwise a duplicate launch may touch hardware and only then fail to bind.
    with service_instance(), socket.socket(socket.AF_INET6 if ":" in args.host else socket.AF_INET) as listener:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            listener.bind((args.host, args.port))
            listener.listen(128)
        except OSError as exc:
            parser.error(f"本机服务端口无法占用，未连接电机。请检查是否已有服务：{exc}")
        server = uvicorn.Server(uvicorn.Config(app, host=args.host, port=args.port, workers=1, access_log=False))
        if args.open_debug:
            import threading
            import time
            import webbrowser

            def open_when_ready():
                for _ in range(60):
                    if server.started and app.state.ready:
                        webbrowser.open(f"http://{host}:{args.port}/motor-debug/")
                        return
                    if server.should_exit:
                        return
                    time.sleep(.2)
            threading.Thread(target=open_when_ready, daemon=True).start()
        print("No motor target is sent at startup. Stop the service with Ctrl+C.", flush=True)
        server.run(sockets=[listener])


if __name__ == "__main__":
    main()
