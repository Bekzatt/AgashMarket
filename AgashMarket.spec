# Сборка AgashMarket.exe:  build.bat  (или pyinstaller --noconfirm AgashMarket.spec)
# Один файл, без консоли. Внутри — касса, бот (запуск: AgashMarket.exe --bot), картинки и миграции.
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

hiddenimports = (
    ["mainBot", "psycopg2", "pyodbc", "certifi"]
    # миграции загружаются alembic'ом динамически (тестовый набор alembic не нужен)
    + collect_submodules("alembic", filter=lambda name: ".testing" not in name)
    + collect_submodules("aiogram")
    + collect_submodules("sqlalchemy.dialects")
    + collect_submodules("logging.config")
)

a = Analysis(
    ["init.py"],
    pathex=["."],
    # certifi — корневые сертификаты для HTTPS (Telegram, GitHub) на любом ноутбуке
    datas=[("images", "images"), ("alembic", "alembic"), ("alembic.ini", ".")] + collect_data_files("certifi"),
    hiddenimports=hiddenimports,
    excludes=["tkinter", "_old_version", "tools"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="AgashMarket",
    icon="images/icon.ico",
    console=False,
    upx=False,
    runtime_tmpdir=None,
)
