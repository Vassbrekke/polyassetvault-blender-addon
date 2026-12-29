"""Register purchased files as a native Blender asset library.

Stdlib helpers live in api.py so tests can import them. bpy is imported
here only; mark_assets.py is a standalone script for background Blender.
"""

from __future__ import annotations

import os
import subprocess

import bpy

from .api import CATALOG_UUID, LIBRARY_NAME, catalog_definition_text, find_cached_asset
from .prefs import get_prefs

CATALOG_FILENAME = "blender_assets.cats.txt"
INDEX_SUFFIX = ".pavindex"
INDEX_VERSION = "v2"


def _norm_path(path: str) -> str:
    return os.path.normcase(os.path.abspath(path)) if path else ""


def _default_library_root() -> str:
    try:
        root = bpy.utils.user_resource("DATAFILES", path="polyassetvault/library")
    except Exception:
        root = ""
    if not root:
        root = os.path.join(os.path.expanduser("~"), "PolyAssetVaultLibrary")
    os.makedirs(root, exist_ok=True)
    return root


def library_root(context=None) -> str:
    prefs = get_prefs(context)
    raw = (prefs.download_dir or "").strip()
    defaultish = raw in {"", "//polyassetvault_library/", "//polyassetvault_library"}
    if defaultish:
        return _default_library_root()
    if raw.startswith("//"):
        if not getattr(bpy.data, "filepath", ""):
            return _default_library_root()
        path = os.path.abspath(bpy.path.abspath(raw))
        os.makedirs(path, exist_ok=True)
        return path
    path = os.path.abspath(os.path.expanduser(raw))
    os.makedirs(path, exist_ok=True)
    return path


def ensure_catalog_file(root: str) -> str:
    os.makedirs(root, exist_ok=True)
    path = os.path.join(root, CATALOG_FILENAME)
    expected = catalog_definition_text()
    current = ""
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as handle:
                current = handle.read()
        except OSError:
            current = ""
    if current != expected:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(expected)
    return path


def ensure_user_library(context=None) -> str:
    ctx = context or bpy.context
    root = library_root(ctx)
    ensure_catalog_file(root)
    libs = ctx.preferences.filepaths.asset_libraries
    norm = _norm_path(root)
    for lib in libs:
        lib_path = _norm_path(bpy.path.abspath(lib.path) if lib.path else "")
        if lib.name == LIBRARY_NAME or lib_path == norm:
            changed = (lib.name != LIBRARY_NAME) or (lib_path != norm)
            lib.name = LIBRARY_NAME
            lib.path = root
            if _set_import_method(lib):
                changed = True
            if changed and not getattr(bpy.app, "background", False):
                try:
                    bpy.ops.wm.save_userpref()
                except Exception:
                    pass
            return root
    lib = None
    if hasattr(libs, "new"):
        try:
            lib = libs.new(name=LIBRARY_NAME)
            lib.path = root
        except Exception:
            lib = None
    if lib is None:
        bpy.ops.preferences.asset_library_add()
        lib = libs[-1]
        lib.name = LIBRARY_NAME
        lib.path = root
    _set_import_method(lib)
    if not getattr(bpy.app, "background", False):
        try:
            bpy.ops.wm.save_userpref()
        except Exception:
            pass
    return root


def _set_import_method(lib) -> bool:
    if not hasattr(lib, "import_method"):
        return False
    current = getattr(lib, "import_method", "")
    for value in ("APPEND", "APPEND_REUSE"):
        if current == value:
            return False
        try:
            lib.import_method = value
            return True
        except (TypeError, ValueError):
            continue
    return False


def refresh_asset_ui(context=None) -> None:
    ctx = context or bpy.context
    try:
        bpy.ops.asset.library_refresh()
    except Exception:
        pass
    for window in ctx.window_manager.windows:
        for area in window.screen.areas:
            if area.type in {"VIEW_3D", "FILE_BROWSER"}:
                area.tag_redraw()


def index_stamp(path: str) -> str:
    return path + INDEX_SUFFIX


def is_indexed(path: str) -> bool:
    stamp = index_stamp(path)
    if not os.path.isfile(stamp):
        return False
    try:
        with open(stamp, "r", encoding="utf-8") as handle:
            return handle.read(32).strip() == INDEX_VERSION
    except OSError:
        return False


def mark_stamp(path: str) -> None:
    try:
        with open(index_stamp(path), "w", encoding="utf-8") as handle:
            handle.write(INDEX_VERSION + "\n")
    except OSError:
        pass


def mark_blend_command(blender_bin: str, script: str, filepath: str) -> list[str]:
    return [
        blender_bin,
        "--factory-startup",
        "--disable-autoexec",
        "--background",
        filepath,
        "--python",
        script,
    ]


def run_mark_blend(
    blender_bin: str,
    script: str,
    filepath: str,
    title: str = "",
    author: str = "",
    preview_path: str = "",
    timeout: int = 90,
) -> bool:
    if not filepath.lower().endswith(".blend") or not os.path.isfile(filepath):
        return False
    preview_ok = bool(preview_path and os.path.isfile(preview_path))
    preview_stamp = filepath + ".pavpreview"
    if is_indexed(filepath) and (not preview_ok or os.path.isfile(preview_stamp)):
        return True
    if not blender_bin or not os.path.isfile(blender_bin) or not os.path.isfile(script):
        return False
    env = os.environ.copy()
    env["PAV_TITLE"] = title or ""
    env["PAV_AUTHOR"] = author or ""
    env["PAV_CATALOG_ID"] = CATALOG_UUID
    env["PAV_PREVIEW"] = preview_path if preview_ok else ""
    try:
        result = subprocess.run(
            mark_blend_command(blender_bin, script, filepath),
            env=env,
            timeout=timeout,
            capture_output=True,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if result.returncode != 0:
        return False
    mark_stamp(filepath)
    if preview_ok:
        try:
            with open(preview_stamp, "w", encoding="utf-8") as handle:
                handle.write("ok\n")
        except OSError:
            pass
    return True


def mark_blend_file(filepath: str, title: str = "", author: str = "") -> bool:
    blender = getattr(bpy.app, "binary_path", "") or ""
    script = os.path.join(os.path.dirname(__file__), "mark_assets.py")
    return run_mark_blend(blender, script, filepath, title=title, author=author)


def index_local_file(filepath: str, title: str = "", author: str = "") -> int:
    """Mark .blend (or .blend files inside a .zip extract) as assets. Returns count."""
    if not filepath or not os.path.isfile(filepath):
        return 0
    lower = filepath.lower()
    marked = 0
    if lower.endswith(".blend"):
        if mark_blend_file(filepath, title, author):
            marked += 1
        return marked
    if lower.endswith(".zip"):
        extract_dir = filepath + "_extracted"
        if os.path.isdir(extract_dir):
            for root, _dirs, files in os.walk(extract_dir):
                for name in files:
                    if name.lower().endswith(".blend"):
                        if mark_blend_file(os.path.join(root, name), title, author):
                            marked += 1
    return marked


_SHELF_RETRY_MAX = 8


def _shelf_writable(space) -> bool:
    if not hasattr(space, "show_region_asset_shelf"):
        return False
    try:
        return not space.is_property_readonly("show_region_asset_shelf")
    except Exception:
        return True


def _select_shelf_library(context) -> None:
    shelf = getattr(context, "asset_shelf", None)
    if shelf is None or not hasattr(shelf, "asset_library_reference"):
        return
    for value in (LIBRARY_NAME, "CUSTOM", "ALL"):
        try:
            shelf.asset_library_reference = value
            return
        except (TypeError, ValueError):
            continue


def show_asset_shelf(context, retries: int = _SHELF_RETRY_MAX) -> int:
    shown = 0
    pending = False
    for window in context.window_manager.windows:
        for area in window.screen.areas:
            if area.type != "VIEW_3D":
                continue
            space = area.spaces.active
            if not hasattr(space, "show_region_asset_shelf"):
                area.tag_redraw()
                continue
            if not _shelf_writable(space):
                pending = True
                area.tag_redraw()
                continue
            try:
                space.show_region_asset_shelf = True
                shown += 1
            except Exception:
                pending = True
            area.tag_redraw()
    try:
        _select_shelf_library(context)
    except Exception:
        pass
    if shown == 0 and pending and retries > 0:
        def _retry():
            try:
                show_asset_shelf(bpy.context, retries=retries - 1)
            except Exception:
                pass
            return None

        try:
            bpy.app.timers.register(_retry, first_interval=0.15)
            return 1
        except Exception:
            return 0
    return shown


def _configure_asset_browser_area(area) -> None:
    space = getattr(area, "spaces", None)
    space = space.active if space else None
    params = getattr(space, "params", None)
    if params is None:
        return
    if hasattr(params, "asset_library_reference"):
        for value in (LIBRARY_NAME, "CUSTOM", "ALL"):
            try:
                params.asset_library_reference = value
                break
            except (TypeError, ValueError):
                continue
    if hasattr(params, "import_method"):
        for value in ("APPEND", "APPEND_REUSE", "FOLLOW_PREFS"):
            try:
                params.import_method = value
                break
            except (TypeError, ValueError):
                continue


def open_asset_browser_area(context) -> bool:
    screen = context.screen
    target = None
    for area in screen.areas:
        if area.ui_type == "ASSETS":
            target = area
            break
    if target is None:
        preferred = ("TEXT_EDITOR", "CONSOLE", "INFO", "NODE_EDITOR")
        for want in preferred:
            for area in screen.areas:
                if area.type == want or area.ui_type == want:
                    area.ui_type = "ASSETS"
                    target = area
                    break
            if target is not None:
                break
    if target is None:
        for area in screen.areas:
            if area.type not in {"VIEW_3D", "PROPERTIES", "OUTLINER", "STATUSBAR"}:
                area.ui_type = "ASSETS"
                target = area
                break
    if target is None:
        return False
    _configure_asset_browser_area(target)

    def _deferred():
        try:
            for window in bpy.context.window_manager.windows:
                for area in window.screen.areas:
                    if area.ui_type == "ASSETS":
                        _configure_asset_browser_area(area)
                        area.tag_redraw()
        except Exception:
            pass
        return None

    try:
        bpy.app.timers.register(_deferred, first_interval=0.05)
    except Exception:
        pass
    return True


class VIEW3D_AST_polyassetvault(bpy.types.AssetShelf):
    bl_idname = "VIEW3D_AST_polyassetvault"
    bl_label = "PolyAssetVault"
    bl_space_type = "VIEW_3D"
    bl_options = {"DEFAULT_VISIBLE", "STORE_ENABLED_CATALOGS_IN_PREFERENCES"}
    bl_default_preview_size = 128
    filter_object = True
    filter_group = True

    @classmethod
    def poll(cls, context):
        return True

    @classmethod
    def asset_poll(cls, asset):
        id_type = getattr(asset, "id_type", "")
        if id_type not in {"OBJECT", "COLLECTION"}:
            return False
        try:
            root = _norm_path(library_root())
        except Exception:
            return True
        raw_lib = getattr(asset, "full_library_path", "") or getattr(asset, "full_path", "") or ""
        lib_path = _norm_path(raw_lib)
        if not lib_path:
            return True
        return lib_path == root or lib_path.startswith(root + os.sep)


def register():
    bpy.utils.register_class(VIEW3D_AST_polyassetvault)


def unregister():
    bpy.utils.unregister_class(VIEW3D_AST_polyassetvault)
