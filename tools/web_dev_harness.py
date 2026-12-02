"""Web 层联调测试桩：注入最小 pyrogram 存根，仅启动 Flask 供接口/前端联调。

仅用于本地验证 React 前端与接口对接，不参与真实下载逻辑。
"""
import os
import sys
import types

# --- 注入最小 pyrogram 存根（web.py 依赖链只需要 Client 类型） ---
if "pyrogram" not in sys.modules:
    pyrogram = types.ModuleType("pyrogram")

    class Client:  # noqa: D401 - 仅作类型占位
        pass

    pyrogram.Client = Client
    sys.modules["pyrogram"] = pyrogram

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from module.app import Application  # noqa: E402
from module import (  # noqa: E402
    archive,
    disk_guard,
    history_store,
    media_server,
    metube,
    notifier,
    organizer,
    web as web_module,
    web_log,
)


def main():
    config_file = os.environ.get("TDL_CONFIG", "config.yaml")
    app = Application(config_file, "data.yaml", "media_downloader")
    if os.path.exists(config_file):
        app.load_config()

    if not app.organize_config.download_root:
        app.organize_config.download_root = app.save_path
    organizer.configure(app.organize_config)
    history_store.configure(os.path.join(app.log_file_path, "history.db"))
    notifier.configure(app.notify_config)
    media_server.configure(app.media_server_config)
    metube.configure(app.metube_config)
    disk_guard.configure(app.disk_guard_config, lambda: app.save_path)
    archive.configure(app.archive_config)
    web_module.bind_app(app)
    web_log.install_log_sink()
    web_log.append_log(
        "INFO",
        f"Web preview harness initialized on http://{app.web_host}:{app.web_port}/app/",
        "web_dev_harness:main",
    )

    flask_app = web_module.get_flask_app()
    if app.web_login_secret:
        web_module.web_login_users = {"root": app.web_login_secret}
    else:
        flask_app.config["LOGIN_DISABLED"] = True

    print(f"Flask serving on http://{app.web_host}:{app.web_port}/app/", flush=True)
    flask_app.run(app.web_host, app.web_port, use_reloader=False)


if __name__ == "__main__":
    main()
