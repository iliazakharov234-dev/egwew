# -*- coding: utf-8 -*-
"""Командная строка монитора (раздел 11 docs/architecture.md)."""
from __future__ import annotations

import argparse
import getpass
import json
import math
import os
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from . import __version__
from .config import configure_logging, load_config
from .models import (
    AppConfig,
    ConfigError,
    ConflictError,
    MonitorError,
    NotFoundError,
    TargetInput,
    ValidationError,
)
from .service import MonitorService


INTERNAL_DEMO_FLAG = "--internal-demo-stand"
_DEMO_PASSWORD_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
_DEMO_WAIT_TIMEOUT_S = 5.0
_FROZEN_DEMO_WAIT_TIMEOUT_S = 20.0


def _is_frozen() -> bool:
    """True для сборки PyInstaller (единый Monitor.exe)."""
    return bool(getattr(sys, "frozen", False))


def _resource_root() -> Path:
    """Корень ресурсов: _MEIPASS в замороженной сборке, корень проекта в исходниках."""
    if _is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass)
    return Path(__file__).resolve().parent.parent


def _prepare_frozen_environment() -> None:
    """Готовит рабочую папку рядом с Monitor.exe и встроенный config/config.json.

    В исходном режиме (не frozen) ничего не меняет, чтобы не влиять на тесты.
    """
    if not _is_frozen():
        return
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    app_dir = Path(sys.executable).resolve().parent
    try:
        os.chdir(app_dir)
    except OSError as exc:
        print(
            f"Предупреждение: не удалось перейти в папку программы {app_dir}: {exc}",
            file=sys.stderr,
        )
    config_dir = app_dir / "config"
    config_file = config_dir / "config.json"
    local_example = config_dir / "config.example.json"
    if not config_file.exists() and not local_example.exists():
        bundled_example = _resource_root() / "config" / "config.example.json"
        if bundled_example.is_file():
            try:
                config_dir.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(bundled_example, config_file)
            except OSError as exc:
                print(
                    f"Предупреждение: не удалось создать {config_file}: {exc}",
                    file=sys.stderr,
                )


def _run_internal_demo_stand(arguments: list[str]) -> int:
    """Скрытый режим Monitor.exe: запуск встроенного demo/target_app.py в процессе."""
    import importlib.util

    script = _resource_root() / "demo" / "target_app.py"
    if not script.is_file():
        print(f"Демонстрационный стенд не найден: {script}", file=sys.stderr)
        return 1
    try:
        spec = importlib.util.spec_from_file_location(
            "_monitor_internal_demo_target", str(script)
        )
        if spec is None or spec.loader is None:
            raise ImportError(f"не удалось загрузить модуль из {script}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        result = module.main(arguments)
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        return code if isinstance(code, int) else 2
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        print(f"Ошибка демонстрационного стенда: {exc}", file=sys.stderr)
        return 1
    return int(result) if isinstance(result, int) else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="Monitor.exe" if _is_frozen() else "python -m monitor",
        description="Система мониторинга сетевой доступности веб-приложения.",
    )
    parser.add_argument(
        "--config",
        metavar="PATH",
        default=None,
        help="путь к файлу настроек (по умолчанию config/config.json или config/config.example.json)",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"monitor {__version__}",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="инициализировать базу и создать администратора")
    p_init.add_argument("--admin-username", metavar="NAME", default="admin")

    p_admin = sub.add_parser("admin", help="управление пользователями")
    admin_sub = p_admin.add_subparsers(dest="admin_command", required=True)

    p_create = admin_sub.add_parser("create", help="создать пользователя")
    p_create.add_argument("--username", metavar="NAME", required=True)
    p_create.add_argument(
        "--role", choices=("admin", "viewer"), default="viewer"
    )

    p_passwd = admin_sub.add_parser("passwd", help="сменить пароль пользователя")
    p_passwd.add_argument("--username", metavar="NAME", required=True)

    admin_sub.add_parser("list", help="список пользователей")

    p_delete = admin_sub.add_parser("delete", help="удалить пользователя")
    p_delete.add_argument("--username", metavar="NAME", required=True)

    p_once = sub.add_parser("once", help="разовая проверка целей")
    p_once.add_argument(
        "--target-id",
        dest="target_ids",
        metavar="ID",
        nargs="+",
        action="extend",
        type=int,
        default=None,
    )

    p_run = sub.add_parser("run", help="запустить монитор и веб-интерфейс")
    p_run.add_argument("--auto-stop-hours", metavar="HOURS", type=float, default=None)

    p_demo = sub.add_parser("demo", help="запустить демонстрационный стенд и монитор")
    p_demo.add_argument("--auto-stop-hours", metavar="HOURS", type=float, default=None)

    p_quick = sub.add_parser(
        "quickstart",
        help="быстрый запуск: демо-пользователи, стенд, монитор, веб-интерфейс и браузер",
    )
    p_quick.add_argument("--auto-stop-hours", metavar="HOURS", type=float, default=None)
    p_quick.add_argument(
        "--no-browser",
        action="store_true",
        help="не открывать браузер автоматически",
    )

    return parser


def _resolve_config_path(value: str | None) -> Path:
    if value:
        return Path(value)
    preferred = Path("config") / "config.json"
    if preferred.exists():
        return preferred
    return Path("config") / "config.example.json"


def _prompt_password_twice() -> str | None:
    try:
        first = getpass.getpass("Пароль: ")
        second = getpass.getpass("Повторите пароль: ")
    except (EOFError, KeyboardInterrupt):
        print("Ввод пароля отменён.", file=sys.stderr)
        return None
    if first != second:
        print("Пароли не совпадают.", file=sys.stderr)
        return None
    if len(first) < 8:
        print("Пароль должен быть не короче 8 символов.", file=sys.stderr)
        return None
    if len(first) > 128:
        print("Пароль должен быть не длиннее 128 символов.", file=sys.stderr)
        return None
    return first


def _find_user_by_name(service: MonitorService, username: str):
    lowered = username.lower()
    for user in service.list_users():
        if user.username.lower() == lowered:
            return user
    return None


def _cmd_init(config: AppConfig, username: str) -> int:
    service = MonitorService(config)
    users = service.list_users()
    if any(u.username.lower() == username.lower() for u in users):
        print(f'Пользователь "{username}" уже существует; изменений нет.')
        return 0
    password = _prompt_password_twice()
    if password is None:
        return 1
    try:
        service.create_user(username, password, "admin")
    except ValidationError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 2
    except ConflictError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    print(f'База данных инициализирована. Администратор "{username}" создан.')
    return 0


def _cmd_admin(config: AppConfig, args: argparse.Namespace) -> int:
    service = MonitorService(config)
    command = args.admin_command
    if command == "list":
        users = service.list_users()
        print("ID  LOGIN  ROLE  CREATED_AT")
        for user in users:
            print(f"{user.id}  {user.username}  {user.role}  {user.created_at}")
        return 0
    if command == "create":
        password = _prompt_password_twice()
        if password is None:
            return 1
        try:
            user = service.create_user(args.username, password, args.role)
        except ValidationError as exc:
            print(f"Ошибка: {exc}", file=sys.stderr)
            return 2
        except ConflictError as exc:
            print(f"Ошибка: {exc}", file=sys.stderr)
            return 1
        print(f'Пользователь "{user.username}" создан (роль {user.role}).')
        return 0
    if command == "passwd":
        user = _find_user_by_name(service, args.username)
        if user is None:
            print(f'Пользователь "{args.username}" не найден.', file=sys.stderr)
            return 1
        password = _prompt_password_twice()
        if password is None:
            return 1
        try:
            service.change_password(user.id, password)
        except ValidationError as exc:
            print(f"Ошибка: {exc}", file=sys.stderr)
            return 2
        except NotFoundError as exc:
            print(f"Ошибка: {exc}", file=sys.stderr)
            return 1
        print(f'Пароль пользователя "{user.username}" изменён.')
        return 0
    if command == "delete":
        user = _find_user_by_name(service, args.username)
        if user is None:
            print(f'Пользователь "{args.username}" не найден.', file=sys.stderr)
            return 1
        try:
            service.delete_user(user.id)
        except (ConflictError, NotFoundError) as exc:
            print(f"Ошибка: {exc}", file=sys.stderr)
            return 1
        print(f'Пользователь "{user.username}" удалён.')
        return 0
    print("Неизвестная команда.", file=sys.stderr)
    return 2


def _cmd_once(config: AppConfig, target_ids: list[int] | None) -> int:
    service = MonitorService(config)
    try:
        results = service.run_once(target_ids)
    except NotFoundError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    targets = {t.id: t for t in service.list_targets(include_disabled=True)}
    print("ID  Цель  Результат  Длительность, мс  Причина")
    for result in results:
        target = targets.get(result.target_id)
        name = target.name if target is not None else str(result.target_id)
        outcome = "успех" if result.success else "неудача"
        reason = (
            ""
            if result.success
            else f"{result.failure_kind}:{result.failure_status}"
        )
        print(
            f"{result.target_id}  {name}  {outcome}  "
            f"{result.duration_ms:.1f}  {reason}"
        )
    total = len(results)
    succeeded = sum(1 for r in results if r.success)
    failed = total - succeeded
    print(f"Всего: {total}, успешных: {succeeded}, неуспешных: {failed}")
    return 0


def _validate_auto_stop(hours: float | None) -> str | None:
    if hours is None:
        return None
    if not math.isfinite(hours) or hours <= 0:
        return "Параметр --auto-stop-hours должен быть положительным числом."
    return None


def _run_until_stop(
    service: MonitorService,
    web: Any,
    auto_stop_hours: float | None,
    *,
    on_after_web_stop: Any = None,
) -> int:
    stop_event = threading.Event()
    reason_box = {"reason": "normal"}
    old_handlers: dict[int, Any] = {}

    def handler(signum: int, frame: Any) -> None:
        reason_box["reason"] = "signal"
        stop_event.set()

    for sig_name in ("SIGTERM", "SIGBREAK", "SIGINT"):
        sig = getattr(signal, sig_name, None)
        if sig is None:
            continue
        try:
            old_handlers[sig] = signal.getsignal(sig)
            signal.signal(sig, handler)
        except (ValueError, OSError, RuntimeError):
            pass

    deadline: float | None = None
    if auto_stop_hours is not None:
        deadline = time.monotonic() + auto_stop_hours * 3600.0

    print(f"Монитор запущен: {web.base_url}")
    print("Откройте веб-интерфейс и войдите под учётной записью администратора.")

    try:
        while not stop_event.is_set():
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    reason_box["reason"] = "auto_stop"
                    break
                wait_time = min(0.2, remaining)
            else:
                wait_time = 0.2
            stop_event.wait(wait_time)
    except KeyboardInterrupt:
        reason_box["reason"] = "signal"

    reason = reason_box["reason"]
    if reason not in ("normal", "signal", "auto_stop", "error"):
        reason = "normal"
    stop_started = time.monotonic()
    try:
        service.stop(timeout=4.5, reason=reason)  # type: ignore[arg-type]
    finally:
        remaining = max(0.0, 5.0 - (time.monotonic() - stop_started))
        try:
            web.stop(timeout=remaining)
        finally:
            for sig, old in old_handlers.items():
                try:
                    signal.signal(sig, old)
                except (ValueError, OSError, RuntimeError):
                    pass
    if on_after_web_stop is not None:
        try:
            on_after_web_stop()
        except Exception:
            pass
    return 0


def _load_web_server(config: AppConfig, service: MonitorService) -> Any:
    from .web.server import WebServer  # ленивый импорт веб-части

    return WebServer(service, config)


def _cmd_run(config: AppConfig, auto_stop_hours: float | None) -> int:
    error = _validate_auto_stop(auto_stop_hours)
    if error:
        print(error, file=sys.stderr)
        return 2
    try:
        service = MonitorService(config)
        service.start()
    except (ConfigError, MonitorError) as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    try:
        web = _load_web_server(config, service)
        web.start()
    except Exception as exc:
        print(f"Ошибка запуска веб-сервера: {exc}", file=sys.stderr)
        try:
            service.stop(timeout=4.0, reason="error")
        except Exception:
            pass
        return 1
    return _run_until_stop(service, web, auto_stop_hours)


def _wait_demo_ready(host: str, control_port: int, proc: subprocess.Popen, timeout_s: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout_s
    url = f"http://{host}:{control_port}/control/status"
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        try:
            with urllib.request.urlopen(url, timeout=0.3) as response:
                if int(getattr(response, "status", 200)) == 200:
                    body = response.read(65536)
                    try:
                        json.loads(body.decode("utf-8"))
                    except Exception:
                        pass
                    return True
        except Exception:
            pass
        time.sleep(0.05)
    return False


def _stop_demo_stand(proc: subprocess.Popen, host: str, control_port: int) -> None:
    if proc.poll() is not None:
        return
    url = f"http://{host}:{control_port}/control/stop"
    try:
        request = urllib.request.Request(
            url,
            data=b"{}",
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=1.0) as response:
            response.read(1024)
    except Exception:
        pass
    try:
        proc.wait(timeout=2.0)
        return
    except Exception:
        pass
    try:
        proc.terminate()
    except Exception:
        pass
    try:
        proc.wait(timeout=1.0)
        return
    except Exception:
        pass
    # Аварийный запасной путь: завершаем дерево процессов (важно для onefile).
    pid = getattr(proc, "pid", None)
    if os.name == "nt" and isinstance(pid, int):
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3.0,
                check=False,
            )
        except Exception:
            pass
    try:
        proc.kill()
    except Exception:
        pass
    try:
        proc.wait(timeout=1.0)
    except Exception:
        pass


def _new_demo_password(length: int = 12) -> str:
    return "".join(secrets.choice(_DEMO_PASSWORD_ALPHABET) for _ in range(length))


def _ensure_demo_user(
    service: MonitorService, username: str, role: str, password: str
) -> None:
    lowered = username.lower()
    existing = None
    for user in service.list_users():
        if user.username.lower() == lowered:
            existing = user
            break
    if existing is None:
        service.create_user(username, password, role)
        print(f"Создана учётная запись {username} (роль {role}).")
        return
    if existing.role != role:
        raise MonitorError(
            f"учётная запись {username} уже существует с ролью {existing.role}, "
            f"требуется роль {role}"
        )
    service.change_password(existing.id, password)
    print(f"Пароль учётной записи {username} обновлён (роль {role}).")


def _open_browser_when_ready(
    base_url: str, login_url: str, timeout_s: float = 40.0
) -> None:
    """Ждёт готовности /login и открывает браузер по умолчанию (фоновый поток)."""
    deadline = time.monotonic() + timeout_s
    ready = False
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(login_url, timeout=0.5) as response:
                code = int(getattr(response, "status", 200))
                response.read(1024)
            if 200 <= code < 400:
                ready = True
                break
        except urllib.error.HTTPError as exc:
            code = int(getattr(exc, "code", 0) or 0)
            try:
                exc.close()
            except Exception:
                pass
            if code in (301, 302, 303, 307, 308, 401, 403):
                ready = True
                break
        except Exception:
            pass
        time.sleep(0.2)
    if not ready:
        return
    try:
        import webbrowser

        webbrowser.open(base_url)
    except Exception:
        pass


def _cmd_demo(
    config: AppConfig,
    config_path: Path,
    auto_stop_hours: float | None,
    *,
    quickstart: bool = False,
    no_browser: bool = False,
) -> int:
    error = _validate_auto_stop(auto_stop_hours)
    if error:
        print(error, file=sys.stderr)
        return 2
    frozen = _is_frozen()
    resource_root = _resource_root()
    script = resource_root / "demo" / "target_app.py"
    if not script.exists():
        print(f"Демонстрационный стенд не найден: {script}", file=sys.stderr)
        return 1
    if quickstart:
        bootstrap_service = MonitorService(config)
        admin_password = _new_demo_password(12)
        viewer_password = _new_demo_password(12)
        _ensure_demo_user(bootstrap_service, "admin", "admin", admin_password)
        _ensure_demo_user(bootstrap_service, "viewer", "viewer", viewer_password)
        print("LOGIN_ADMIN=admin")
        print(f"PASSWORD_ADMIN={admin_password}")
        print("LOGIN_VIEWER=viewer")
        print(f"PASSWORD_VIEWER={viewer_password}")
        try:
            sys.stdout.flush()
        except Exception:
            pass
    host = config.demo.bind_host
    control_port = int(config.demo.control_port)
    absolute_config = Path(config_path).resolve()
    if frozen:
        cmd = [sys.executable, INTERNAL_DEMO_FLAG, "--config", str(absolute_config)]
        popen_cwd = str(Path(sys.executable).resolve().parent)
    else:
        project_root = Path(__file__).resolve().parent.parent
        cmd = [sys.executable, str(script), "--config", str(absolute_config)]
        popen_cwd = str(project_root)
    popen_kwargs: dict[str, Any] = {"cwd": popen_cwd}
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
    try:
        proc = subprocess.Popen(cmd, **popen_kwargs)
    except OSError as exc:
        print(f"Не удалось запустить демонстрационный стенд: {exc}", file=sys.stderr)
        return 1
    service: MonitorService | None = None
    web: Any = None
    started = False
    try:
        wait_timeout = _FROZEN_DEMO_WAIT_TIMEOUT_S if frozen else _DEMO_WAIT_TIMEOUT_S
        if not _wait_demo_ready(host, control_port, proc, timeout_s=wait_timeout):
            print("Демонстрационный стенд не запустился.", file=sys.stderr)
            return 1
        service = MonitorService(config)
        users = service.list_users()
        if not any(u.role == "admin" for u in users):
            hint = "Monitor.exe init" if frozen else "python -m monitor init"
            print(
                f"Сначала выполните {hint}",
                file=sys.stderr,
            )
            return 1
        targets = service.list_targets(include_disabled=True)
        if not any(t.name == "Демо-стенд" for t in targets):
            demo_address = f"http://127.0.0.1:{int(config.demo.port)}/health"
            service.create_target(
                TargetInput(
                    name="Демо-стенд",
                    address=demo_address,
                    port=int(config.demo.port),
                    checks=("tcp", "http"),
                    interval_s=10.0,
                    timeout_s=5.0,
                    failure_threshold=3,
                    recovery_threshold=2,
                    expected_substring=config.demo.content,
                    forbidden_substring=None,
                    enabled=True,
                )
            )
        service.start()
        started = True
        web = _load_web_server(config, service)
        web.start()
        if quickstart:
            print(f"Веб-интерфейс: {web.base_url}")
            print("Для остановки нажмите Ctrl+C.")
            try:
                sys.stdout.flush()
            except Exception:
                pass
            if not no_browser:
                opener = threading.Thread(
                    target=_open_browser_when_ready,
                    args=(web.base_url, f"{web.base_url}/login"),
                    name="monitor-open-browser",
                    daemon=True,
                )
                opener.start()
        return _run_until_stop(
            service,
            web,
            auto_stop_hours,
            on_after_web_stop=lambda: _stop_demo_stand(proc, host, control_port),
        )
    except Exception as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        if started and service is not None:
            try:
                service.stop(timeout=4.0, reason="error")
            except Exception:
                pass
        return 1
    finally:
        if proc.poll() is None:
            _stop_demo_stand(proc, host, control_port)


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:]) if argv is None else list(argv)
    if raw_argv and raw_argv[0] == INTERNAL_DEMO_FLAG:
        return _run_internal_demo_stand(raw_argv[1:])
    if _is_frozen():
        _prepare_frozen_environment()
        if not raw_argv:
            # Двойной клик по Monitor.exe в замороженной сборке — быстрый запуск демо.
            raw_argv = ["quickstart"]
    parser = build_parser()
    try:
        args = parser.parse_args(raw_argv)
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        return code if isinstance(code, int) else 2

    config_path = _resolve_config_path(args.config)
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        print(f"Ошибка конфигурации: {exc}", file=sys.stderr)
        return 2
    try:
        configure_logging(config)
    except OSError as exc:
        print(f"Ошибка настройки журналирования: {exc}", file=sys.stderr)
        return 1

    try:
        if args.command == "init":
            return _cmd_init(config, args.admin_username)
        if args.command == "admin":
            return _cmd_admin(config, args)
        if args.command == "once":
            return _cmd_once(config, args.target_ids)
        if args.command == "run":
            return _cmd_run(config, args.auto_stop_hours)
        if args.command == "demo":
            return _cmd_demo(config, config_path, args.auto_stop_hours)
        if args.command == "quickstart":
            return _cmd_demo(
                config,
                config_path,
                args.auto_stop_hours,
                quickstart=True,
                no_browser=bool(args.no_browser),
            )
    except ConfigError as exc:
        print(f"Ошибка конфигурации: {exc}", file=sys.stderr)
        return 2
    except MonitorError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Остановлено пользователем.", file=sys.stderr)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
