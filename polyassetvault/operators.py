"""Operators: sign in, browse, buy (browser checkout), import, list."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import threading
import webbrowser

import bpy
from bpy.app.handlers import persistent
from bpy.props import BoolProperty, CollectionProperty, EnumProperty, FloatProperty, IntProperty, StringProperty
from bpy.types import FileHandler, Menu, Operator, OperatorFileListElement, PropertyGroup, UIList
from bpy_extras.io_utils import ImportHelper

from .api import (
    ADDON_VERSION,
    CATEGORIES,
    LICENSE_ENUM,
    SEED_TAGS,
    AddonAPIError,
    AddonClient,
    apply_suggested_tag,
    build_listing_fields,
    category_api_slug,
    category_enum_id,
    category_enum_items,
    clear_library_cache,
    collect_tags,
    creator_request_status,
    dashboard_page_url,
    download_github_release_zip,
    fetch_github_latest_release,
    find_cached_asset,
    has_creator_access,
    is_newer_version,
    is_png_file,
    is_glb_file,
    listing_creator_error,
    listing_file_paths,
    listing_price_error,
    load_library_cache,
    login_page_url,
    normalize_tags,
    pbr_workflow_api,
    preview_file,
    product_cache_dir,
    product_page_url,
    resolve_public_origin,
    safe_extract_zip,
    save_library_cache,
    texture_resolution_api,
    validate_base_url,
)
from .auth import LoginCallback
from .prefs import get_prefs

_CATEGORY_ITEMS = category_enum_items()
_CATEGORY_FILTER = (("ALL", "All categories", ""),) + _CATEGORY_ITEMS


def _client(context) -> AddonClient:
    prefs = get_prefs(context)
    return AddonClient(
        resolve_public_origin(prefs.api_base_url),
        token=prefs.get_token(),
        site_url=resolve_public_origin(prefs.site_url),
    )


def _signed_in(context) -> bool:
    try:
        return bool(get_prefs(context).get_token())
    except Exception:
        return False


def _require_signin(operator, context) -> bool:
    if _signed_in(context):
        return True
    operator.report({"ERROR"}, "Sign in on the Account tab first.")
    return False


def _show_sidebar(context) -> None:
    screen = getattr(context, "screen", None)
    if screen is None:
        return
    for area in screen.areas:
        if area.type != "VIEW_3D":
            continue
        space = area.spaces.active
        try:
            space.show_region_ui = True
        except Exception:
            pass
        area.tag_redraw()


def _report_api(operator, exc: AddonAPIError):
    if exc.status == 401:
        signed_in = False
        try:
            prefs = get_prefs(bpy.context)
            signed_in = bool(prefs.get_token())
            prefs.clear_token()
        except Exception:
            pass
        operator.report(
            {"ERROR"},
            "Session expired. Sign in again." if signed_in else "Sign in on the Account tab first.",
        )
        return
    operator.report({"ERROR"}, str(exc))


def _remember_tags(wm, products) -> None:
    existing = {item.name for item in wm.pav_tags}
    for tag in list(SEED_TAGS) + collect_tags(products):
        if tag and tag not in existing:
            wm.pav_tags.add().name = tag
            existing.add(tag)


def _fill_products(collection, products, *, owned_default=False, wm=None):
    collection.clear()
    for product in products or []:
        item = collection.add()
        item.name = product.get("title") or "Untitled"
        item.product_id = str(product.get("productId") or "")
        item.title = product.get("title") or "Untitled"
        item.author = product.get("author") or ""
        item.short_description = product.get("shortDescription") or ""
        item.category = product.get("category") or ""
        item.currency = product.get("currency") or "USD"
        try:
            item.price = float(product.get("price") or 0)
        except (TypeError, ValueError):
            item.price = 0.0
        item.owned = bool(product.get("owned", owned_default))
        item.status = product.get("status") or ""
        item.thumbnail = product.get("thumbnail") or ""
    if wm is not None:
        _remember_tags(wm, products)


def _active_product(collection, index):
    if 0 <= index < len(collection):
        return collection[index]
    return None


def _resolve_download_dir(context) -> str:
    from .assets import library_root

    return library_root(context)


_RENDERABLE_TYPES = {
    "MESH",
    "CURVE",
    "SURFACE",
    "META",
    "FONT",
    "VOLUME",
    "GPENCIL",
    "GREASEPENCIL",
}


def _editable_target_collection():
    col = getattr(bpy.context, "collection", None)
    if col is not None and getattr(col, "library", None) is None:
        return col
    return bpy.context.scene.collection


def _ensure_imported_renderable(objects) -> None:
    renderable = [
        obj
        for obj in objects
        if getattr(obj, "type", "") in _RENDERABLE_TYPES and getattr(obj, "library", None) is None
    ]
    if renderable and all(getattr(obj, "hide_render", False) for obj in renderable):
        for obj in renderable:
            try:
                obj.hide_render = False
            except Exception:
                pass


def _import_blend(filepath: str, link: bool = False) -> list:
    imported_objects = []
    with bpy.data.libraries.load(filepath, link=link) as (data_from, data_to):
        data_to.objects = list(data_from.objects)
        data_to.collections = list(data_from.collections)

    scene_col = _editable_target_collection()
    cols = [coll for coll in data_to.collections if coll is not None]
    child_cols = set()
    for coll in cols:
        child_cols.update(getattr(coll, "children_recursive", ()))
    top_cols = [coll for coll in cols if coll not in child_cols]

    seen_objs = set()
    if link:
        for coll in top_cols:
            inst = bpy.data.objects.new(coll.name, None)
            inst.instance_type = "COLLECTION"
            inst.instance_collection = coll
            scene_col.objects.link(inst)
            imported_objects.append(inst)
            seen_objs.update(obj for obj in getattr(coll, "all_objects", ()) if obj is not None)
        loose = [obj for obj in data_to.objects if obj is not None and obj not in seen_objs]
        if loose:
            stem = os.path.splitext(os.path.basename(filepath))[0] or "LinkedAsset"
            wrap = bpy.data.collections.new(stem[:63])
            for obj in loose:
                try:
                    wrap.objects.link(obj)
                except RuntimeError:
                    pass
            inst = bpy.data.objects.new(stem[:63], None)
            inst.instance_type = "COLLECTION"
            inst.instance_collection = wrap
            scene_col.objects.link(inst)
            imported_objects.append(inst)
        return imported_objects

    for coll in top_cols:
        try:
            scene_col.children.link(coll)
        except RuntimeError:
            pass
        for sub in [coll] + list(getattr(coll, "children_recursive", ())):
            try:
                sub.hide_render = False
                sub.hide_viewport = False
            except Exception:
                pass
        for obj in getattr(coll, "all_objects", ()):
            if obj is not None and obj not in seen_objs:
                seen_objs.add(obj)
                imported_objects.append(obj)

    for obj in data_to.objects:
        if obj is None or obj in seen_objs:
            continue
        try:
            scene_col.objects.link(obj)
        except RuntimeError:
            pass
        seen_objs.add(obj)
        imported_objects.append(obj)

    _ensure_imported_renderable(imported_objects)
    return imported_objects


def _import_downloaded_objects(filepath: str, link: bool = False) -> tuple[str, list]:
    lower = filepath.lower()
    if lower.endswith(".blend"):
        objects = _import_blend(filepath, link=link)
        return f"Imported {len(objects)} object(s) from {os.path.basename(filepath)}", objects
    if lower.endswith(".zip"):
        extract_dir = filepath + "_extracted"
        os.makedirs(extract_dir, exist_ok=True)
        safe_extract_zip(filepath, extract_dir)
        blends = []
        for root, _dirs, files in os.walk(extract_dir):
            for name in files:
                if name.lower().endswith(".blend"):
                    blends.append(os.path.join(root, name))
        if not blends:
            return (
                f"Downloaded {os.path.basename(filepath)} (no .blend inside). Extracted to {extract_dir}",
                [],
            )
        objects = []
        for blend in blends:
            objects.extend(_import_blend(blend, link=link))
        return f"Imported {len(objects)} object(s) from {len(blends)} .blend file(s)", objects
    return f"Saved {os.path.basename(filepath)} — open it from the download folder", []


def _place_objects(objects, location) -> None:
    if not objects or location is None:
        return
    try:
        from mathutils import Vector
    except ImportError:
        return
    try:
        bpy.context.view_layer.update()
    except Exception:
        pass
    imported = set(objects)
    roots = [obj for obj in objects if obj.parent not in imported] or list(objects)
    coords = [obj.matrix_world.translation.copy() for obj in roots]
    if not coords:
        return
    center = sum(coords, Vector()) / len(coords)
    delta = Vector(location) - center
    for obj in roots:
        if getattr(obj, "library", None) is not None:
            continue
        obj.location = obj.location + delta
    for obj in bpy.context.view_layer.objects:
        try:
            obj.select_set(False)
        except RuntimeError:
            pass
    for obj in objects:
        try:
            obj.select_set(True)
        except RuntimeError:
            pass
    for obj in roots:
        if obj.name in bpy.context.view_layer.objects:
            bpy.context.view_layer.objects.active = obj
            break


def _region_under_mouse(context, event):
    mx, my = event.mouse_x, event.mouse_y
    for window in context.window_manager.windows:
        for area in window.screen.areas:
            if not (area.x <= mx < area.x + area.width and area.y <= my < area.y + area.height):
                continue
            for region in area.regions:
                if region.x <= mx < region.x + region.width and region.y <= my < region.y + region.height:
                    return window, area, region
    return None, None, None


def _drop_location(context, event):
    from bpy_extras import view3d_utils

    fallback = context.scene.cursor.location.copy()
    _window, area, region = _region_under_mouse(context, event)
    if area is None or area.type != "VIEW_3D" or region is None or region.type != "WINDOW":
        return fallback
    space = area.spaces.active
    rv3d = getattr(space, "region_3d", None)
    if rv3d is None:
        return fallback
    coord = (event.mouse_x - region.x, event.mouse_y - region.y)
    origin = view3d_utils.region_2d_to_origin_3d(region, rv3d, coord)
    direction = view3d_utils.region_2d_to_vector_3d(region, rv3d, coord)
    depsgraph = context.evaluated_depsgraph_get()
    hit, loc, _normal, _index, _obj, _matrix = context.scene.ray_cast(depsgraph, origin, direction)
    if hit:
        return loc
    return view3d_utils.region_2d_to_location_3d(region, rv3d, coord, fallback)


def _ensure_local_file(context, product_id: str) -> str:
    dest_dir = product_cache_dir(_resolve_download_dir(context), product_id)
    cached = find_cached_asset(dest_dir)
    if cached:
        return cached
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, "download.bin")
    return _client(context).download_product(product_id, dest)


def _preview_path(context, product_id: str) -> str:
    return preview_file(product_cache_dir(_resolve_download_dir(context), product_id))


_bg_refresh_lock = threading.Lock()
_bg_refresh_running = False


def _download_missing_previews(client: AddonClient, root: str, products) -> bool:
    downloaded = False
    for product in products or []:
        if not isinstance(product, dict):
            continue
        pid = str(product.get("productId") or "").strip()
        thumb = str(product.get("thumbnail") or "").strip()
        if not pid or not thumb:
            continue
        dest_dir = product_cache_dir(root, pid)
        dest = preview_file(dest_dir)
        if os.path.isfile(dest):
            continue
        try:
            os.makedirs(dest_dir, exist_ok=True)
            client.download_to(thumb, dest)
            downloaded = True
        except Exception:
            continue
    return downloaded


def _hydrate_library_from_cache(context=None) -> int:
    ctx = context or bpy.context
    wm = getattr(ctx, "window_manager", None)
    if wm is None or not hasattr(wm, "pav_library"):
        return 0
    if len(wm.pav_library) > 0:
        return len(wm.pav_library)
    try:
        cached = load_library_cache(_resolve_download_dir(ctx))
    except Exception:
        return 0
    if not cached:
        return 0
    _fill_products(wm.pav_library, cached, owned_default=True, wm=wm)
    return len(wm.pav_library)


def _start_background_library_refresh(context=None, *, force: bool = False) -> None:
    global _bg_refresh_running
    ctx = context or bpy.context
    try:
        prefs = get_prefs(ctx)
        if not prefs.get_token():
            return
        client = _client(ctx)
        root = _resolve_download_dir(ctx)
        wm = ctx.window_manager
        need_account = not bool(getattr(wm.pav, "account_loaded", False))
        if not force and len(wm.pav_library) > 0 and not need_account:
            return
    except Exception:
        return

    with _bg_refresh_lock:
        if _bg_refresh_running:
            return
        _bg_refresh_running = True

    def worker():
        global _bg_refresh_running
        purchases = None
        me = None
        try:
            data = client.purchases()
            purchases = data.get("purchases") or []
            save_library_cache(root, purchases)
            _download_missing_previews(client, root, purchases)
        except Exception:
            purchases = None
        if need_account:
            try:
                me = client.me()
            except Exception:
                me = None

        def apply_on_main():
            try:
                wm_now = bpy.context.window_manager
                if purchases is not None and hasattr(wm_now, "pav_library"):
                    _fill_products(wm_now.pav_library, purchases, owned_default=True, wm=wm_now)
                if isinstance(me, dict) and hasattr(wm_now, "pav"):
                    _apply_account_state(wm_now.pav, me)
                _redraw_view3d(bpy.context)
            except Exception:
                pass
            return None

        try:
            bpy.app.timers.register(apply_on_main, first_interval=0.0)
        except Exception:
            pass
        finally:
            with _bg_refresh_lock:
                _bg_refresh_running = False

    threading.Thread(target=worker, daemon=True).start()


def _bootstrap_session(*, fetch_remote: bool = True) -> None:
    try:
        from .assets import ensure_user_library

        ensure_user_library(bpy.context)
    except Exception:
        pass
    try:
        if _hydrate_library_from_cache(bpy.context):
            _redraw_view3d(bpy.context)
    except Exception:
        pass
    if fetch_remote:
        _start_background_library_refresh(bpy.context)


def _startup_bootstrap_timer():
    _bootstrap_session(fetch_remote=True)
    return None


@persistent
def _on_load_post(_dummy):
    try:
        bpy.app.timers.register(_startup_bootstrap_timer, first_interval=0.1)
    except Exception:
        _bootstrap_session(fetch_remote=True)


def _import_product_at(context, product_id: str, location) -> str:
    saved = _ensure_local_file(context, product_id)
    link = getattr(context.window_manager.pav, "import_mode", "APPEND") == "LINK"
    message, objects = _import_downloaded_objects(saved, link=link)
    _place_objects(objects, location)
    return message


def _redraw_view3d(context):
    for window in context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()


def _set_listing_thumb(context, path: str) -> None:
    from . import thumbs

    state = context.window_manager.pav
    thumbs.forget("listing_thumb")
    state.listing_thumb_file = path
    state.listing_thumb_rev += 1
    _redraw_view3d(context)


# ── Property groups ──────────────────────────────────────────────────────────


class PAV_PG_tag(PropertyGroup):
    """Marketplace tag name lives on PropertyGroup.name."""


class PAV_PG_product(PropertyGroup):
    product_id: StringProperty()
    title: StringProperty()
    author: StringProperty()
    short_description: StringProperty()
    category: StringProperty()
    currency: StringProperty()
    price: FloatProperty()
    owned: BoolProperty()
    status: StringProperty()
    thumbnail: StringProperty()


def _on_tab_change(self, context):
    tab = getattr(self, "tab", "")
    if tab == "ACCOUNT":
        if _signed_in(context) and not getattr(self, "account_loaded", False):
            def _refresh_account():
                try:
                    bpy.ops.pav.refresh_account()
                except Exception:
                    pass
                return None

            try:
                bpy.app.timers.register(_refresh_account, first_interval=0.05)
            except Exception:
                pass
        return
    if tab == "BROWSE":
        if _signed_in(context) and len(getattr(context.window_manager, "pav_browse", [])) == 0:
            def _browse():
                try:
                    wm = bpy.context.window_manager
                    if wm.pav.tab == "BROWSE" and len(wm.pav_browse) == 0:
                        bpy.ops.pav.browse()
                except Exception:
                    pass
                return None

            try:
                bpy.app.timers.register(_browse, first_interval=0.05)
            except Exception:
                pass
        return
    if tab == "LIBRARY":
        try:
            _hydrate_library_from_cache(context)
            _start_background_library_refresh(context)
        except Exception:
            pass
        return
    if tab != "LIST":
        return
    if _signed_in(context) and not getattr(self, "account_loaded", False):
        def _refresh_for_list():
            try:
                bpy.ops.pav.refresh_account()
            except Exception:
                pass
            return None

        try:
            bpy.app.timers.register(_refresh_for_list, first_interval=0.05)
        except Exception:
            pass
    if not getattr(self, "stripe_connected", False):
        self.listing_price = 0.0
    try:
        from .listing import apply_stats, scene_stats

        apply_stats(self, scene_stats(context), overwrite=False)
    except Exception:
        pass


def _on_stripe_connected(self, context):
    if not getattr(self, "stripe_connected", False) and float(getattr(self, "listing_price", 0) or 0) > 0:
        self.listing_price = 0.0


class PAV_PG_state(PropertyGroup):
    tab: EnumProperty(
        name="Tab",
        items=(
            ("ACCOUNT", "Account", "Sign in and account status"),
            ("BROWSE", "Browse", "Search the marketplace"),
            ("LIBRARY", "Library", "Purchased assets"),
            ("LIST", "List", "Publish a listing from this file"),
        ),
        default="ACCOUNT",
        update=_on_tab_change,
    )
    search: StringProperty(name="Search", default="")
    category: EnumProperty(name="Category", items=_CATEGORY_FILTER, default="ALL")
    browse_index: IntProperty(name="Browse index", default=0)
    library_index: IntProperty(name="Library index", default=0)
    mine_index: IntProperty(name="My listings index", default=0)
    listing_title: StringProperty(name="Title", default="")
    listing_description: StringProperty(name="Description", default="", subtype="NONE")
    listing_tags: StringProperty(name="Tags", description="Comma-separated", default="blender")
    listing_price: FloatProperty(name="Price", default=0.0, min=0.0, soft_max=999)
    listing_category: EnumProperty(name="Category", items=_CATEGORY_ITEMS, default="cat_3d_models")
    listing_status: EnumProperty(
        name="Status",
        items=(
            ("draft", "Draft", "Save without publishing"),
            ("published", "Published", "List on the marketplace"),
        ),
        default="draft",
    )
    listing_scope: EnumProperty(
        name="Contents",
        items=(
            ("SELECTED", "Selected objects", "Write a new .blend from the selection"),
            ("FILE", "Entire file", "Upload a copy of this .blend"),
        ),
        default="SELECTED",
    )
    listing_short: StringProperty(name="Short description", default="")
    listing_license: EnumProperty(name="License", items=LICENSE_ENUM, default="CC_BY_40")
    listing_currency: EnumProperty(
        name="Currency",
        items=(("USD", "USD", ""), ("EUR", "EUR", "")),
        default="USD",
    )
    listing_thumb_source: EnumProperty(
        name="Thumbnail",
        items=(
            ("VIEWPORT", "3D Viewport", "OpenGL capture of the active 3D View"),
            ("CAMERA", "Camera render", "Render the scene camera"),
            ("FILE", "Image file", "Use a PNG/JPEG you pick"),
        ),
        default="VIEWPORT",
    )
    listing_thumb_file: StringProperty(name="Thumbnail file", default="", subtype="FILE_PATH")
    listing_glb_file: StringProperty(name="3D preview file", default="")
    listing_polygon: StringProperty(name="Polygons", default="")
    listing_rigged: BoolProperty(name="Rigged", default=False)
    listing_animated: BoolProperty(name="Animated", default=False)
    listing_uv: BoolProperty(name="UV unwrapped", default=False)
    listing_render_ready: BoolProperty(name="Render-ready", default=False)
    listing_lods: BoolProperty(name="LODs", default=False)
    listing_texture: EnumProperty(
        name="Textures",
        items=(
            ("AUTO", "Auto", "Omit unless a size was detected"),
            ("res_1K", "1K", ""),
            ("res_2K", "2K", ""),
            ("res_4K", "4K", ""),
            ("res_8K", "8K", ""),
            ("res_procedural", "Procedural", ""),
        ),
        default="AUTO",
    )
    listing_pbr: EnumProperty(
        name="PBR",
        items=(
            ("NONE", "None", ""),
            ("metallic_roughness", "Metallic-Roughness", ""),
            ("specular_glossiness", "Specular-Glossiness", ""),
        ),
        default="NONE",
    )
    listing_engine: StringProperty(name="Target engine", default="Blender")
    listing_video: StringProperty(name="Video preview URL", default="")
    listing_thumb_rev: IntProperty(default=0)
    listing_hint: StringProperty(default="")
    listing_show_advanced: BoolProperty(
        name="Show scene details",
        description="Show polygon count, rig, UVs, and other fields filled from the scene",
        default=False,
    )
    status_message: StringProperty(name="Status", default="")
    account_name: StringProperty(default="")
    account_type: StringProperty(default="")
    account_loaded: BoolProperty(default=False)
    creator_access: BoolProperty(default=False)
    creator_request_status: StringProperty(default="")
    stripe_connected: BoolProperty(default=False, update=_on_stripe_connected)
    update_latest: StringProperty(default="")
    import_mode: EnumProperty(
        name="Import",
        items=(
            ("APPEND", "Append", "Copy datablocks into this file"),
            ("LINK", "Link", "Link from the library (lighter, stays connected)"),
        ),
        default="APPEND",
    )


class PAV_UL_products(UIList):
    bl_idname = "PAV_UL_products"

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        from . import thumbs

        row = layout.row(align=True)
        preview = _preview_path(context, item.product_id)
        icon_value = thumbs.icon_id(item.product_id, preview)
        if icon_value:
            row.label(text=item.title or "Untitled", icon_value=icon_value)
        else:
            row.label(text=item.title or "Untitled", icon="MESH_CUBE")
        if item.owned:
            actions = row.row(align=True)
            op_imp = actions.operator("pav.import_product", text="", icon="IMPORT", emboss=False)
            op_imp.product_id = item.product_id
            op_imp.source = "LIBRARY" if active_propname == "library_index" else "BROWSE"
            op_place = actions.operator("pav.drag_import", text="", icon="CURSOR", emboss=False)
            op_place.product_id = item.product_id
            op_place.title = item.title
        elif item.status:
            row.label(text=item.status)
        else:
            price = "Free" if item.price <= 0 else f"{item.currency} {item.price:g}"
            row.label(text=price)


# ── Auth ─────────────────────────────────────────────────────────────────────


class PAV_OT_login(Operator):
    bl_idname = "pav.login"
    bl_label = "Sign in"
    bl_description = "Open the PolyAssetVault sign-in page and link this Blender"

    _callback: LoginCallback | None = None
    _timer = None

    def invoke(self, context, event):
        prefs = get_prefs(context)
        try:
            validate_base_url(resolve_public_origin(prefs.site_url))
            validate_base_url(resolve_public_origin(prefs.api_base_url))
        except AddonAPIError:
            self.report({"ERROR"}, "Site URL and API base URL must be http(s) with a host.")
            return {"CANCELLED"}
        callback = LoginCallback()
        try:
            port = callback.start()
        except Exception as exc:
            self.report({"ERROR"}, f"Could not start login listener: {exc}")
            return {"CANCELLED"}
        try:
            url = login_page_url(prefs.site_url, port, callback.state)
        except AddonAPIError as exc:
            callback.stop()
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        webbrowser.open(url)
        self._callback = callback
        wm = context.window_manager
        self._timer = wm.event_timer_add(0.4, window=context.window)
        wm.modal_handler_add(self)
        state = context.window_manager.pav
        state.status_message = "Waiting for browser sign-in…"
        self.report({"INFO"}, "Complete sign-in in the browser, then return here.")
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        callback = self._callback
        if event.type == "ESC":
            self._cleanup(context)
            self.report({"INFO"}, "Sign-in cancelled.")
            return {"CANCELLED"}
        if event.type != "TIMER":
            return {"PASS_THROUGH"}
        if callback is None:
            self._cleanup(context)
            return {"CANCELLED"}
        if callback.error:
            self.report({"ERROR"}, callback.error)
            self._cleanup(context)
            return {"CANCELLED"}
        jwt = callback.poll()
        if jwt:
            return self._exchange(context, jwt)
        if callback.expired():
            self.report({"ERROR"}, "Sign-in timed out.")
            self._cleanup(context)
            return {"CANCELLED"}
        return {"PASS_THROUGH"}

    def _exchange(self, context, jwt: str):
        prefs = get_prefs(context)
        try:
            client = AddonClient(
                resolve_public_origin(prefs.api_base_url),
                site_url=resolve_public_origin(prefs.site_url),
            )
            payload = client.issue_device_token(
                jwt,
                device_name=f"Blender {bpy.app.version_string}",
                blender_version=getattr(bpy.app, "version_string", ""),
                addon_version=ADDON_VERSION,
                platform=sys.platform,
            )
        except AddonAPIError as exc:
            _report_api(self, exc)
            self._cleanup(context)
            return {"CANCELLED"}
        token = payload.get("deviceToken") or ""
        if not token:
            self.report({"ERROR"}, "Server did not return a device token.")
            self._cleanup(context)
            return {"CANCELLED"}
        prefs.set_token(token)
        self._cleanup(context)
        bpy.ops.pav.refresh_account()
        _start_background_library_refresh(context, force=True)
        self.report({"INFO"}, f"Signed in as {payload.get('username') or 'user'}.")
        return {"FINISHED"}

    def _cleanup(self, context):
        if self._timer is not None:
            context.window_manager.event_timer_remove(self._timer)
            self._timer = None
        if self._callback is not None:
            self._callback.stop()
            self._callback = None


class PAV_OT_logout(Operator):
    bl_idname = "pav.logout"
    bl_label = "Sign out"

    @classmethod
    def poll(cls, context):
        return _signed_in(context)

    def execute(self, context):
        prefs = get_prefs(context)
        if prefs.get_token():
            try:
                _client(context).logout()
            except AddonAPIError:
                pass
        prefs.clear_token()
        try:
            clear_library_cache(_resolve_download_dir(context))
        except Exception:
            pass
        wm = context.window_manager
        wm.pav_browse.clear()
        wm.pav_library.clear()
        wm.pav_mine.clear()
        wm.pav.account_name = ""
        wm.pav.account_type = ""
        wm.pav.account_loaded = False
        wm.pav.creator_access = False
        wm.pav.creator_request_status = ""
        wm.pav.stripe_connected = False
        wm.pav.status_message = "Signed out"
        self.report({"INFO"}, "Signed out.")
        return {"FINISHED"}


def _apply_account_state(state, me) -> None:
    state.account_name = me.get("displayName") or me.get("username") or state.account_name
    state.account_type = me.get("userType") or state.account_type
    state.creator_request_status = creator_request_status(me)
    state.creator_access = has_creator_access(me)
    state.stripe_connected = bool(me.get("stripeConnected"))
    state.account_loaded = True


class PAV_OT_refresh_account(Operator):
    bl_idname = "pav.refresh_account"
    bl_label = "Refresh account"
    bl_description = "Reload your PolyAssetVault account status"

    @classmethod
    def poll(cls, context):
        return _signed_in(context)

    def execute(self, context):
        state = context.window_manager.pav
        try:
            me = _client(context).me()
        except AddonAPIError as exc:
            if exc.status == 403:
                state.creator_access = False
                state.account_loaded = True
            _report_api(self, exc)
            return {"CANCELLED"}
        _apply_account_state(state, me)
        state.status_message = f"Signed in as {state.account_name}"
        return {"FINISHED"}


class PAV_OT_open_dashboard(Operator):
    bl_idname = "pav.open_dashboard"
    bl_label = "Open website"
    bl_description = "Open your PolyAssetVault dashboard in the browser"

    def execute(self, context):
        try:
            url = dashboard_page_url(get_prefs(context).site_url)
        except AddonAPIError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        webbrowser.open(url)
        return {"FINISHED"}


# ── Browse / library ─────────────────────────────────────────────────────────


class PAV_OT_browse(Operator):
    bl_idname = "pav.browse"
    bl_label = "Search marketplace"
    bl_description = "Search the PolyAssetVault catalog"

    @classmethod
    def poll(cls, context):
        return _signed_in(context)

    def execute(self, context):
        state = context.window_manager.pav
        try:
            data = _client(context).browse(
                search=state.search,
                category=category_api_slug(state.category),
                page=1,
                limit=30,
            )
        except AddonAPIError as exc:
            _report_api(self, exc)
            return {"CANCELLED"}
        products = data.get("products") or []
        _fill_products(context.window_manager.pav_browse, products, wm=context.window_manager)
        state.browse_index = 0
        state.tab = "BROWSE"
        state.status_message = f"{data.get('total', len(context.window_manager.pav_browse))} listing(s)"
        try:
            root = _resolve_download_dir(context)
            client = _client(context)

            def _fetch_thumbs():
                if _download_missing_previews(client, root, products):
                    try:
                        bpy.app.timers.register(
                            lambda: (_redraw_view3d(bpy.context), None)[1],
                            first_interval=0.0,
                        )
                    except Exception:
                        pass

            threading.Thread(target=_fetch_thumbs, daemon=True).start()
        except Exception:
            pass
        return {"FINISHED"}


class PAV_OT_refresh_library(Operator):
    bl_idname = "pav.refresh_library"
    bl_label = "Refresh library"
    bl_description = "Reload assets you have purchased"

    @classmethod
    def poll(cls, context):
        return _signed_in(context)

    def execute(self, context):
        try:
            data = _client(context).purchases()
        except AddonAPIError as exc:
            _report_api(self, exc)
            return {"CANCELLED"}
        purchases = data.get("purchases") or []
        _fill_products(
            context.window_manager.pav_library,
            purchases,
            owned_default=True,
            wm=context.window_manager,
        )
        try:
            root = _resolve_download_dir(context)
            save_library_cache(root, purchases)
            client = _client(context)

            def _fetch_thumbs():
                if _download_missing_previews(client, root, purchases):
                    try:
                        bpy.app.timers.register(
                            lambda: (_redraw_view3d(bpy.context), None)[1],
                            first_interval=0.0,
                        )
                    except Exception:
                        pass

            threading.Thread(target=_fetch_thumbs, daemon=True).start()
        except Exception:
            pass
        context.window_manager.pav.tab = "LIBRARY"
        context.window_manager.pav.status_message = (
            f"{data.get('total', len(context.window_manager.pav_library))} purchase(s)"
        )
        return {"FINISHED"}


class PAV_OT_refresh_mine(Operator):
    bl_idname = "pav.refresh_mine"
    bl_label = "Refresh my listings"
    bl_description = "Reload listings you have published"

    @classmethod
    def poll(cls, context):
        return _signed_in(context)

    def execute(self, context):
        try:
            data = _client(context).my_products()
        except AddonAPIError as exc:
            _report_api(self, exc)
            return {"CANCELLED"}
        _fill_products(context.window_manager.pav_mine, data.get("products") or [], wm=context.window_manager)
        context.window_manager.pav.status_message = (
            f"{data.get('total', len(context.window_manager.pav_mine))} of your listing(s)"
        )
        return {"FINISHED"}


class PAV_OT_buy(Operator):
    bl_idname = "pav.buy"
    bl_label = "Buy on PolyAssetVault"
    bl_description = "Open checkout in the browser. Cards never go through Blender."

    @classmethod
    def poll(cls, context):
        return _signed_in(context)

    source: EnumProperty(
        items=(("BROWSE", "Browse", ""), ("LIBRARY", "Library", "")),
        default="BROWSE",
    )

    def execute(self, context):
        wm = context.window_manager
        item = (
            _active_product(wm.pav_browse, wm.pav.browse_index)
            if self.source == "BROWSE"
            else _active_product(wm.pav_library, wm.pav.library_index)
        )
        if item is None or not item.product_id:
            self.report({"ERROR"}, "Select a product first.")
            return {"CANCELLED"}
        try:
            url = product_page_url(get_prefs(context).site_url, item.product_id)
        except AddonAPIError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        webbrowser.open(url)
        wm.pav.status_message = "Checkout opened in the browser. Refresh Library after paying."
        self.report({"INFO"}, "Finish payment in the browser, then refresh Library.")
        return {"FINISHED"}


class PAV_OT_open_listing(Operator):
    bl_idname = "pav.open_listing"
    bl_label = "Open listing on site"

    @classmethod
    def poll(cls, context):
        return _signed_in(context)

    def execute(self, context):
        wm = context.window_manager
        item = _active_product(wm.pav_mine, wm.pav.mine_index)
        if item is None or not item.product_id:
            self.report({"ERROR"}, "Select a listing first.")
            return {"CANCELLED"}
        try:
            url = product_page_url(get_prefs(context).site_url, item.product_id)
        except AddonAPIError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        webbrowser.open(url)
        return {"FINISHED"}


class PAV_OT_import_product(Operator):
    bl_idname = "pav.import_product"
    bl_label = "Import into scene"
    bl_description = "Download a purchased asset and place it at the 3D cursor"
    bl_options = {"REGISTER", "UNDO"}

    source: EnumProperty(
        items=(("BROWSE", "Browse", ""), ("LIBRARY", "Library", "")),
        default="LIBRARY",
    )
    product_id: StringProperty(default="", options={"SKIP_SAVE"})

    @classmethod
    def poll(cls, context):
        return _signed_in(context)

    def execute(self, context):
        wm = context.window_manager
        pid = (self.product_id or "").strip()
        if not pid:
            item = (
                _active_product(wm.pav_library, wm.pav.library_index)
                if self.source == "LIBRARY"
                else _active_product(wm.pav_browse, wm.pav.browse_index)
            )
            pid = item.product_id if item is not None else ""
        if not pid:
            self.report({"ERROR"}, "Select a purchased product first.")
            return {"CANCELLED"}
        try:
            message = _import_product_at(context, pid, context.scene.cursor.location.copy())
        except AddonAPIError as exc:
            _report_api(self, exc)
            return {"CANCELLED"}
        except Exception as exc:
            self.report({"ERROR"}, f"Import failed: {exc}")
            return {"CANCELLED"}
        wm.pav.status_message = message
        self.report({"INFO"}, message)
        return {"FINISHED"}


class PAV_OT_drag_import(Operator):
    bl_idname = "pav.drag_import"
    bl_label = "Place in Viewport"
    bl_description = "Click anywhere in the 3D View to place this asset on a surface or at the cursor"
    bl_options = {"REGISTER", "UNDO"}

    product_id: StringProperty(default="", options={"SKIP_SAVE"})
    title: StringProperty(default="", options={"SKIP_SAVE"})

    _handle = None

    def _draw_hud(self, context):
        try:
            import blf
        except ImportError:
            return
        label = self.title or "asset"
        font_id = 0
        blf.size(font_id, 18)
        blf.color(font_id, 1.0, 1.0, 1.0, 1.0)
        blf.position(font_id, 24, 48, 0)
        blf.draw(font_id, f"Click in 3D View to place “{label}”")
        blf.size(font_id, 12)
        blf.position(font_id, 24, 30, 0)
        blf.draw(font_id, "Left-click to place  ·  Enter for 3D cursor  ·  Right-click / Esc to cancel")

    @classmethod
    def poll(cls, context):
        return _signed_in(context)

    def invoke(self, context, event):
        if not self.product_id:
            item = _active_product(context.window_manager.pav_library, context.window_manager.pav.library_index)
            if item is None or not item.product_id:
                item = _active_product(context.window_manager.pav_browse, context.window_manager.pav.browse_index)
            if item is None or not item.product_id:
                self.report({"ERROR"}, "Select a purchased product first.")
                return {"CANCELLED"}
            self.product_id = item.product_id
            self.title = item.title
        context.window.cursor_modal_set("CROSSHAIR")
        try:
            context.workspace.status_text_set(
                f"Left-click in 3D View to place “{self.title or 'asset'}” · Enter for 3D cursor · Esc to cancel"
            )
        except Exception:
            pass
        self._handle = bpy.types.SpaceView3D.draw_handler_add(
            self._draw_hud, (context,), "WINDOW", "POST_PIXEL"
        )
        context.window_manager.modal_handler_add(self)
        _redraw_view3d(context)
        return {"RUNNING_MODAL"}

    def _finish_at(self, context, location):
        try:
            message = _import_product_at(context, self.product_id, location)
        except AddonAPIError as exc:
            self._cleanup(context)
            _report_api(self, exc)
            return {"CANCELLED"}
        except Exception as exc:
            self._cleanup(context)
            self.report({"ERROR"}, f"Import failed: {exc}")
            return {"CANCELLED"}
        context.window_manager.pav.status_message = message
        self._cleanup(context)
        self.report({"INFO"}, message)
        return {"FINISHED"}

    def modal(self, context, event):
        if event.type in {"RIGHTMOUSE", "ESC"}:
            self._cleanup(context)
            self.report({"INFO"}, "Placement cancelled.")
            return {"CANCELLED"}
        if event.type in {"RET", "NUMPAD_ENTER", "SPACE"} and event.value == "PRESS":
            return self._finish_at(context, context.scene.cursor.location.copy())
        if event.type == "MOUSEMOVE":
            _redraw_view3d(context)
            return {"RUNNING_MODAL"}
        if event.type == "LEFTMOUSE" and event.value == "PRESS":
            _window, area, region = _region_under_mouse(context, event)
            if area is None or area.type != "VIEW_3D" or region is None or region.type != "WINDOW":
                self._cleanup(context)
                self.report({"INFO"}, "Placement cancelled.")
                return {"CANCELLED"}
            return self._finish_at(context, _drop_location(context, event))
        return {"RUNNING_MODAL"}

    def execute(self, context):
        if not self.product_id:
            item = _active_product(context.window_manager.pav_library, context.window_manager.pav.library_index)
            if item is None or not item.product_id:
                item = _active_product(context.window_manager.pav_browse, context.window_manager.pav.browse_index)
            if item is None or not item.product_id:
                self.report({"ERROR"}, "Select a purchased product first.")
                return {"CANCELLED"}
            self.product_id = item.product_id
        try:
            message = _import_product_at(context, self.product_id, context.scene.cursor.location.copy())
        except AddonAPIError as exc:
            _report_api(self, exc)
            return {"CANCELLED"}
        except Exception as exc:
            self.report({"ERROR"}, f"Import failed: {exc}")
            return {"CANCELLED"}
        context.window_manager.pav.status_message = message
        self.report({"INFO"}, message)
        return {"FINISHED"}

    def _cleanup(self, context):
        try:
            context.window.cursor_modal_restore()
        except Exception:
            pass
        try:
            context.workspace.status_text_set(None)
        except Exception:
            pass
        if self._handle is not None:
            try:
                bpy.types.SpaceView3D.draw_handler_remove(self._handle, "WINDOW")
            except Exception:
                pass
            self._handle = None
        _redraw_view3d(context)


class PAV_OT_drop_files(Operator):
    bl_idname = "pav.drop_files"
    bl_label = "Drop asset files into scene"
    bl_options = {"REGISTER", "UNDO", "INTERNAL"}

    directory: StringProperty(subtype="DIR_PATH", options={"SKIP_SAVE", "HIDDEN"})
    files: CollectionProperty(type=OperatorFileListElement, options={"SKIP_SAVE", "HIDDEN"})

    def invoke(self, context, event):
        location = _drop_location(context, event)
        return self._import_listed(context, location)

    def execute(self, context):
        return self._import_listed(context, context.scene.cursor.location.copy())

    def _import_listed(self, context, location):
        imported = []
        names = []
        for entry in self.files:
            name = os.path.basename(getattr(entry, "name", "") or "")
            if not name or name in (".", ".."):
                continue
            lower = name.lower()
            if not lower.endswith((".blend", ".zip")):
                continue
            directory = os.path.abspath(self.directory)
            path = os.path.abspath(os.path.join(directory, name))
            try:
                if os.path.commonpath([directory, path]) != directory:
                    continue
            except ValueError:
                continue
            if not os.path.isfile(path):
                continue
            try:
                _message, objects = _import_downloaded_objects(path)
            except Exception as exc:
                self.report({"ERROR"}, f"Could not import {name}: {exc}")
                continue
            imported.extend(objects)
            names.append(name)
        if not names:
            self.report({"ERROR"}, "No .blend or .zip to import.")
            return {"CANCELLED"}
        _place_objects(imported, location)
        message = f"Dropped {len(names)} file(s), {len(imported)} object(s)"
        context.window_manager.pav.status_message = message
        self.report({"INFO"}, message)
        return {"FINISHED"}


class PAV_FH_blend(FileHandler):
    bl_idname = "PAV_FH_blend"
    bl_label = "Import PolyAssetVault asset"
    bl_import_operator = "pav.drop_files"
    bl_file_extensions = ".blend;.zip"

    @classmethod
    def poll_drop(cls, context):
        area = getattr(context, "area", None)
        region = getattr(context, "region", None)
        return bool(area and area.type == "VIEW_3D" and region and region.type == "WINDOW")


# ── List / sell ──────────────────────────────────────────────────────────────


def _safe_blend_name(title: str) -> str:
    text = "".join(c if c.isalnum() or c in "-_" else "_" for c in (title or "asset"))
    text = text.strip("_")[:48] or "asset"
    return f"{text}.blend"


def _gather_listing_datablocks(context):
    blocks = set(context.selected_objects)
    extra = set()
    for obj in list(blocks):
        data = getattr(obj, "data", None)
        if data is not None:
            extra.add(data)
        for slot in getattr(obj, "material_slots", []) or []:
            mat = getattr(slot, "material", None)
            if mat is not None:
                extra.add(mat)
        anim = getattr(obj, "animation_data", None)
        if anim is not None and getattr(anim, "action", None):
            extra.add(anim.action)
    blocks.update(extra)
    return blocks


def _export_listing_blend(context, blend_path: str, scope: str) -> None:
    if scope == "SELECTED":
        blocks = _gather_listing_datablocks(context)
        if not blocks:
            raise RuntimeError("Nothing selected to write into a .blend")
        bpy.data.libraries.write(blend_path, blocks, fake_user=True)
        if not os.path.isfile(blend_path) or os.path.getsize(blend_path) < 512:
            bpy.ops.wm.save_as_mainfile(filepath=blend_path, copy=True, check_existing=False)
    else:
        bpy.ops.wm.save_as_mainfile(filepath=blend_path, copy=True, check_existing=False)
    if not os.path.isfile(blend_path) or os.path.getsize(blend_path) < 512:
        raise RuntimeError("Failed to write a .blend file (missing or empty)")


class PAV_OT_list_asset(Operator):
    bl_idname = "pav.list_asset"
    bl_label = "Upload listing"
    bl_description = "Export the selection or this file and create a marketplace listing"

    @classmethod
    def poll(cls, context):
        return _signed_in(context)

    def invoke(self, context, event):
        return self._begin(context, modal=True)

    def execute(self, context):
        return self._begin(context, modal=False)

    def _validate(self, context):
        from .listing import apply_stats, scene_stats

        state = context.window_manager.pav
        try:
            apply_stats(state, scene_stats(context), overwrite=False)
        except Exception:
            pass
        title = (state.listing_title or "").strip()
        if not title:
            return "Give the listing a title."
        price = float(state.listing_price or 0)
        try:
            me = _client(context).me()
        except AddonAPIError as exc:
            if exc.status == 401:
                try:
                    get_prefs(context).clear_token()
                except Exception:
                    pass
                return "Session expired. Sign in again."
            if exc.status == 403:
                state.creator_access = False
                state.account_loaded = True
                return exc.message or "Creator access required."
            return "Could not verify account permissions. Refresh your account and try again."
        else:
            _apply_account_state(state, me)
        err = listing_creator_error(me)
        if err:
            return err
        err = listing_price_error(price, stripe_connected=bool(state.stripe_connected))
        if err:
            return err
        if state.listing_scope == "SELECTED" and not context.selected_objects:
            return "Select objects to list, or switch to Entire file."
        return ""

    def _begin(self, context, modal: bool):
        from .listing import file_size_label, glb_cache_path, scene_stats, write_thumbnail

        err = self._validate(context)
        if err:
            self.report({"ERROR"}, err)
            return {"CANCELLED"}
        state = context.window_manager.pav
        state.status_message = "Exporting listing…"
        title = (state.listing_title or "").strip()
        tmp = tempfile.mkdtemp(prefix="pav_list_")
        blend_name = _safe_blend_name(title)
        blend_path = os.path.join(tmp, blend_name)
        thumb_path = os.path.join(tmp, "thumbnail.png")
        glb_path = os.path.join(tmp, os.path.splitext(blend_name)[0] + ".glb")
        try:
            _export_listing_blend(context, blend_path, state.listing_scope)
            if is_png_file(state.listing_thumb_file):
                import shutil

                shutil.copy2(state.listing_thumb_file, thumb_path)
            else:
                written = write_thumbnail(
                    context,
                    thumb_path,
                    state.listing_thumb_source,
                    state.listing_thumb_file,
                )
                if written and written != thumb_path and is_png_file(written):
                    import shutil

                    shutil.copy2(written, thumb_path)
        except Exception as exc:
            self.report({"ERROR"}, f"Could not export: {exc}")
            return {"CANCELLED"}

        if not os.path.isfile(blend_path) or os.path.getsize(blend_path) < 512:
            self.report({"ERROR"}, "Did not write a .blend to upload. Try Entire file.")
            return {"CANCELLED"}

        cached_glb = os.path.abspath(glb_cache_path(context))
        src_glb = os.path.abspath(state.listing_glb_file) if state.listing_glb_file else ""
        if src_glb == cached_glb and is_glb_file(src_glb):
            try:
                shutil.copy2(src_glb, glb_path)
            except OSError:
                pass

        files = listing_file_paths(thumb_path, blend_path, glb_path)
        if not files or not is_png_file(files[0]):
            self.report(
                {"ERROR"},
                "Need a PNG thumbnail first. Capture the viewport or pick an image on the List tab.",
            )
            return {"CANCELLED"}
        if not any(path.lower().endswith(".blend") for path in files):
            self.report({"ERROR"}, "Did not write a .blend to upload. Try Entire file.")
            return {"CANCELLED"}

        version = str(getattr(bpy.app, "version_string", "") or "").strip()
        stats = {}
        try:
            stats = scene_stats(context) or {}
        except Exception:
            stats = {}
        specs = {
            "polygonCount": int(state.listing_polygon) if str(state.listing_polygon).isdigit() else 0,
            "fileFormats": ["BLEND"],
            "software": ["Blender"],
            "version": version,
            "compatibility": ["Blender"],
        }
        if stats.get("dimensions"):
            specs["dimensions"] = stats["dimensions"]
        fields = build_listing_fields(
            title=title,
            description=state.listing_description or title,
            short_description=state.listing_short or state.listing_description or title,
            price=0.0 if not state.stripe_connected else float(state.listing_price or 0),
            currency=state.listing_currency or "USD",
            category=state.listing_category,
            tags=state.listing_tags or "blender",
            status=state.listing_status,
            file_format="BLEND",
            polygon_count=state.listing_polygon,
            texture_resolution=texture_resolution_api(state.listing_texture),
            rigged=bool(state.listing_rigged),
            animated=bool(state.listing_animated),
            file_size=file_size_label(blend_path),
            software_version=f"Blender {version}".strip(),
            license=state.listing_license,
            render_ready=bool(state.listing_render_ready),
            pbr_workflow=pbr_workflow_api(state.listing_pbr),
            uv_unwrapped=bool(state.listing_uv),
            lods=bool(state.listing_lods),
            target_engine=state.listing_engine,
            video_preview_url=state.listing_video,
            specifications=specs,
        )
        client = _client(context)
        if not modal:
            return self._finish_upload(context, client, fields, files, title, state.listing_status)

        state.status_message = "Uploading listing… (Blender stays interactive)"
        self._upload = {"result": None, "error": None, "title": title, "status": state.listing_status}
        thread = threading.Thread(
            target=self._upload_worker,
            args=(client, fields, files),
            daemon=True,
        )
        self._thread = thread
        thread.start()
        wm = context.window_manager
        self._timer = wm.event_timer_add(0.2, window=context.window)
        wm.modal_handler_add(self)
        return {"RUNNING_MODAL"}

    def _upload_worker(self, client, fields, files):
        try:
            self._upload["result"] = client.create_product(fields, files)
        except Exception as exc:
            self._upload["error"] = exc

    def modal(self, context, event):
        if event.type == "ESC":
            context.window_manager.pav.status_message = "Upload still running in the background…"
            self._cleanup_timer(context)
            return {"CANCELLED"}
        if event.type != "TIMER":
            return {"PASS_THROUGH"}
        if self._thread.is_alive():
            return {"PASS_THROUGH"}
        self._cleanup_timer(context)
        error = self._upload.get("error")
        if error:
            if isinstance(error, AddonAPIError):
                _report_api(self, error)
            else:
                self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        return self._apply_created(
            context,
            self._upload.get("result") or {},
            self._upload.get("title") or "",
            self._upload.get("status") or "draft",
        )

    def _finish_upload(self, context, client, fields, files, title, status):
        try:
            created = client.create_product(fields, files)
        except AddonAPIError as exc:
            _report_api(self, exc)
            return {"CANCELLED"}
        return self._apply_created(context, created, title, status)

    def _apply_created(self, context, created, title, status):
        created = created or {}
        product = created.get("product") if isinstance(created.get("product"), dict) else created
        assets = (product or {}).get("assets") or []

        def _asset_name(asset) -> str:
            return str((asset or {}).get("originalName") or (asset or {}).get("filename") or "").lower()

        has_blend = any(
            _asset_name(asset).endswith(".blend") for asset in assets if isinstance(asset, dict)
        )
        has_glb = any(
            _asset_name(asset).endswith((".glb", ".gltf")) for asset in assets if isinstance(asset, dict)
        )
        has_thumb = any(
            bool((asset or {}).get("isThumbnail"))
            or str((asset or {}).get("type") or "") == "image"
            or str((asset or {}).get("mimeType") or "").startswith("image/")
            for asset in assets
            if isinstance(asset, dict)
        )
        removed = created.get("removedFiles") or []
        if created.get("savedAsDraft") or created.get("_http_status") == 207 or removed or (assets and not has_blend):
            detail = removed or created.get("warnings") or created.get("errors") or created.get("message") or "no .blend in the listing"
            self.report({"ERROR"}, f"Listing saved but the .blend was not kept: {detail}")
        elif not has_thumb:
            self.report({"WARNING"}, "Listed, but the site did not keep the PNG as thumbnail — edit Files on the website.")
        elif created.get("errors"):
            self.report({"WARNING"}, f"Listed with warnings: {created.get('errors')}")
        product_id = str(
            created.get("_id")
            or created.get("productId")
            or (product or {}).get("_id")
            or ""
        )
        state = context.window_manager.pav
        bits = []
        if has_blend:
            bits.append(".blend")
        if has_thumb:
            bits.append("thumbnail")
        if has_glb:
            bits.append("3D preview")
        extra = (" with " + ", ".join(bits)) if bits else " (check Files on the website)"
        state.status_message = f"Listed '{title}' as {status}{extra}" + (f" ({product_id})" if product_id else "")
        try:
            bpy.ops.pav.refresh_mine()
        except Exception:
            pass
        self.report({"INFO"}, state.status_message)
        return {"FINISHED"}

    def _cleanup_timer(self, context):
        if getattr(self, "_timer", None) is not None:
            context.window_manager.event_timer_remove(self._timer)
            self._timer = None


class PAV_OT_fill_listing(Operator):
    bl_idname = "pav.fill_listing"
    bl_label = "Fill from scene"
    bl_description = "Read title, tags, polygons, rig, animation, UVs, and PBR from the current file"

    def execute(self, context):
        from .listing import apply_stats, scene_stats

        apply_stats(context.window_manager.pav, scene_stats(context), overwrite=True)
        state = context.window_manager.pav
        known = [item.name for item in context.window_manager.pav_tags]
        state.listing_tags = normalize_tags(state.listing_tags, known)
        self.report({"INFO"}, "Listing fields filled from the scene.")
        return {"FINISHED"}


class PAV_OT_capture_thumbnail(Operator):
    bl_idname = "pav.capture_thumbnail"
    bl_label = "Capture thumbnail"
    bl_description = "Write a PNG from the 3D View or the camera and use it as the listing thumbnail"

    def execute(self, context):
        from .listing import thumb_cache_path, write_thumbnail

        state = context.window_manager.pav
        dest = thumb_cache_path(context)
        source = "CAMERA" if state.listing_thumb_source == "CAMERA" else "VIEWPORT"
        if source == "CAMERA" and context.scene.camera is None:
            self.report({"ERROR"}, "Add a camera, or switch Thumbnail to 3D Viewport.")
            return {"CANCELLED"}
        written = write_thumbnail(context, dest, source, "")
        if not written or not is_png_file(written):
            self.report({"ERROR"}, "Could not write a PNG thumbnail. Pick an image file instead.")
            return {"CANCELLED"}
        state.listing_thumb_source = source
        _set_listing_thumb(context, written)
        self.report({"INFO"}, "Thumbnail captured.")
        return {"FINISHED"}


class PAV_OT_pick_thumbnail(Operator, ImportHelper):
    bl_idname = "pav.pick_thumbnail"
    bl_label = "Pick thumbnail"
    bl_description = "Use a PNG or JPEG as the listing thumbnail"
    filename_ext = ".png"
    filter_glob: StringProperty(default="*.png;*.jpg;*.jpeg;*.webp", options={"HIDDEN"})

    def execute(self, context):
        from .listing import thumb_cache_path, write_thumbnail

        src = self.filepath
        if not src or not os.path.isfile(src):
            self.report({"ERROR"}, "Pick an image file.")
            return {"CANCELLED"}
        dest = thumb_cache_path(context)
        written = write_thumbnail(context, dest, "FILE", src)
        if not written or not is_png_file(written):
            self.report({"ERROR"}, "Could not convert that image to PNG.")
            return {"CANCELLED"}
        context.window_manager.pav.listing_thumb_source = "FILE"
        _set_listing_thumb(context, written)
        self.report({"INFO"}, "Thumbnail set.")
        return {"FINISHED"}


class PAV_OT_export_listing_glb(Operator):
    bl_idname = "pav.export_listing_glb"
    bl_label = "Generate 3D preview"
    bl_description = "Export a GLB for the website 3D viewer. It is only uploaded when you list."

    def execute(self, context):
        from .listing import glb_cache_path, write_listing_glb

        state = context.window_manager.pav
        if state.listing_scope == "SELECTED" and not context.selected_objects:
            self.report({"ERROR"}, "Select objects first, or switch to Entire file.")
            return {"CANCELLED"}
        dest = glb_cache_path(context)
        written = write_listing_glb(context, dest, state.listing_scope)
        if not written or not is_glb_file(written):
            self.report({"ERROR"}, "Could not export a GLB. Enable Blender’s glTF exporter and try again.")
            return {"CANCELLED"}
        state.listing_glb_file = written
        state.status_message = "3D preview ready. It will be sent when you upload."
        _redraw_view3d(context)
        self.report({"INFO"}, "3D preview ready. Upload listing to send it with the .blend.")
        return {"FINISHED"}


class PAV_OT_open_prefs(Operator):
    bl_idname = "pav.open_prefs"
    bl_label = "Addon preferences"

    def execute(self, context):
        bpy.ops.screen.userpref_show("INVOKE_DEFAULT")
        prefs = context.preferences
        for section in ("EXTENSIONS", "ADDONS"):
            try:
                prefs.active_section = section
                break
            except (TypeError, ValueError):
                continue
        show = getattr(getattr(bpy.ops, "preferences", None), "addon_show", None)
        if show is not None:
            try:
                from .prefs import ADDON_ID

                show(module=ADDON_ID)
            except Exception:
                pass
        return {"FINISHED"}


class PAV_OT_save_prefs(Operator):
    bl_idname = "pav.save_prefs"
    bl_label = "Save preferences now"
    bl_description = "Write addon settings (download folder, site URL) to disk so they survive a restart"

    def execute(self, context):
        try:
            bpy.ops.wm.save_userpref()
        except Exception as exc:
            self.report({"ERROR"}, f"Could not save preferences: {exc}")
            return {"CANCELLED"}
        self.report({"INFO"}, "Preferences saved.")
        return {"FINISHED"}


_update_pending = False


def _extension_repo_name() -> str:
    parts = (__package__ or "").split(".")
    if len(parts) >= 3 and parts[0] == "bl_ext" and parts[1]:
        return parts[1]
    try:
        for repo in bpy.context.preferences.extensions.repos:
            if getattr(repo, "enabled", True) and not getattr(repo, "use_remote_url", False):
                if getattr(repo, "module", ""):
                    return repo.module
    except Exception:
        pass
    return "user_default"


def _install_release_zip(filepath: str) -> None:
    ext_ops = getattr(bpy.ops, "extensions", None)
    install_files = getattr(ext_ops, "package_install_files", None)
    if install_files is not None:
        try:
            res = install_files(
                "EXEC_DEFAULT",
                filepath=filepath,
                repo=_extension_repo_name(),
                enable_on_install=True,
                overwrite=True,
            )
        except TypeError:
            res = install_files(
                "EXEC_DEFAULT",
                filepath=filepath,
                enable_on_install=True,
                overwrite=True,
            )
        if res and "FINISHED" in res:
            return
        raise RuntimeError(f"Extension install did not finish ({res})")
    bpy.ops.preferences.addon_install("EXEC_DEFAULT", filepath=filepath, overwrite=True)


def _set_post_update_status(message: str) -> None:
    try:
        wm = getattr(bpy.context, "window_manager", None)
        state = getattr(wm, "pav", None)
        if state is not None:
            state.status_message = message
        if wm is not None:
            for window in wm.windows:
                for area in window.screen.areas:
                    if area.type in {"VIEW_3D", "PREFERENCES"}:
                        area.tag_redraw()
    except Exception:
        pass


def _finish_deferred_update(zip_path: str, tmp_dir: str, version: str):
    global _update_pending
    error = None
    try:
        _install_release_zip(zip_path)
    except Exception as exc:
        error = exc
    finally:
        _update_pending = False
        shutil.rmtree(tmp_dir, ignore_errors=True)
    if error is not None:
        _set_post_update_status(
            f"Could not install {version} ({error}). Download from GitHub Releases and use Install from Disk."
        )
    else:
        _set_post_update_status(f"Installed {version}. Restart Blender.")
    return None


class PAV_OT_check_update(Operator):
    bl_idname = "pav.check_update"
    bl_label = "Check for update"
    bl_description = "Ask GitHub Releases whether a newer PolyAssetVault zip is published"

    def execute(self, context):
        try:
            release = fetch_github_latest_release()
        except AddonAPIError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        version = release["version"]
        state = context.window_manager.pav
        state.update_latest = version
        if is_newer_version(version, ADDON_VERSION):
            state.status_message = f"Update {version} is available"
            self.report({"INFO"}, f"Update {version} is available.")
        else:
            state.status_message = f"Addon {ADDON_VERSION} is the latest release"
            self.report({"INFO"}, f"Already on {ADDON_VERSION}.")
        return {"FINISHED"}


class PAV_OT_install_update(Operator):
    bl_idname = "pav.install_update"
    bl_label = "Install update"
    bl_description = "Download the latest official zip from GitHub and install it over this addon"

    def execute(self, context):
        global _update_pending
        if _update_pending:
            self.report({"INFO"}, "Update install already in progress.")
            return {"CANCELLED"}
        try:
            release = fetch_github_latest_release()
        except AddonAPIError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        version = release["version"]
        state = context.window_manager.pav
        state.update_latest = version
        if not is_newer_version(version, ADDON_VERSION):
            state.status_message = f"Addon {ADDON_VERSION} is the latest release"
            self.report({"INFO"}, f"Already on {ADDON_VERSION}.")
            return {"CANCELLED"}
        tmp = tempfile.mkdtemp(prefix="pav_update_")
        zip_path = os.path.join(tmp, f"polyassetvault-{version}.zip")
        try:
            download_github_release_zip(version, zip_path)
        except AddonAPIError as exc:
            shutil.rmtree(tmp, ignore_errors=True)
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        except Exception as exc:
            shutil.rmtree(tmp, ignore_errors=True)
            self.report(
                {"ERROR"},
                f"Could not download the update zip ({exc}). Download it from GitHub Releases and use Install from Disk.",
            )
            return {"CANCELLED"}
        _update_pending = True
        state.status_message = f"Installing {version}…"
        try:
            # Defer self-install past operator return so unregister() does not
            # free this operator or WindowManager.pav while execute() is active.
            bpy.app.timers.register(
                lambda: _finish_deferred_update(zip_path, tmp, version),
                first_interval=0.05,
            )
        except Exception as exc:
            _update_pending = False
            shutil.rmtree(tmp, ignore_errors=True)
            self.report(
                {"ERROR"},
                f"Could not schedule the update ({exc}). Download it from GitHub Releases and use Install from Disk.",
            )
            return {"CANCELLED"}
        self.report({"INFO"}, f"Installing {version}…")
        return {"FINISHED"}


class PAV_OT_use_tag(Operator):
    bl_idname = "pav.use_tag"
    bl_label = "Add tag"
    bl_description = "Add this marketplace tag to the listing"
    tag: StringProperty()

    def execute(self, context):
        state = context.window_manager.pav
        known = [item.name for item in context.window_manager.pav_tags]
        state.listing_tags = apply_suggested_tag(state.listing_tags, self.tag, known)
        return {"FINISHED"}


class PAV_MT_tags(Menu):
    bl_label = "Existing tags"
    bl_idname = "PAV_MT_tags"

    def draw(self, context):
        tags = [item.name for item in context.window_manager.pav_tags]
        if not tags:
            self.layout.label(text="Browse the catalog once to load more tags")
            return
        for tag in tags[:80]:
            op = self.layout.operator("pav.use_tag", text=tag)
            op.tag = tag


class PAV_OT_show_asset_shelf(Operator):
    bl_idname = "pav.show_asset_shelf"
    bl_label = "Show Asset Shelf"
    bl_description = "Open the Asset Shelf at the bottom of the 3D View"

    def execute(self, context):
        from .assets import ensure_user_library, show_asset_shelf

        ensure_user_library(context)
        try:
            shown = show_asset_shelf(context)
        except Exception as exc:
            self.report({"ERROR"}, f"Could not open the Asset Shelf: {exc}")
            return {"CANCELLED"}
        if not shown:
            self.report({"WARNING"}, "No 3D View to show the Asset Shelf on.")
            return {"CANCELLED"}
        self.report({"INFO"}, "Asset Shelf is open. Drag a thumbnail into the 3D View.")
        return {"FINISHED"}


class PAV_OT_open_asset_browser(Operator):
    bl_idname = "pav.open_asset_browser"
    bl_label = "Open Asset Browser"
    bl_description = "Turn a spare editor into the Asset Browser (library PolyAssetVault)"

    def execute(self, context):
        from .assets import ensure_user_library, open_asset_browser_area, refresh_asset_ui

        ensure_user_library(context)
        refresh_asset_ui(context)
        if not open_asset_browser_area(context):
            self.report(
                {"WARNING"},
                "Split an editor, set Editor Type to Asset Browser, then choose library PolyAssetVault.",
            )
            return {"CANCELLED"}
        self.report({"INFO"}, "Asset Browser opened on the PolyAssetVault library.")
        return {"FINISHED"}


class PAV_OT_sync_asset_browser(Operator):
    bl_idname = "pav.sync_asset_browser"
    bl_label = "Sync to Asset Browser"
    bl_description = "Download purchases and index them so they appear in the Asset Shelf and Asset Browser"

    @classmethod
    def poll(cls, context):
        return _signed_in(context)

    def invoke(self, context, event):
        return self._start(context)

    def execute(self, context):
        return self._start(context)

    def _start(self, context):
        from .assets import ensure_user_library, library_root
        from .api import find_cached_asset, preview_file, product_cache_dir

        try:
            ensure_user_library(context)
        except Exception as exc:
            self.report({"ERROR"}, f"Could not register asset library: {exc}")
            return {"CANCELLED"}
        wm = context.window_manager
        items = list(wm.pav_library)
        if not items:
            try:
                data = _client(context).purchases()
            except AddonAPIError as exc:
                _report_api(self, exc)
                return {"CANCELLED"}
            purchases = data.get("purchases") or []
            _fill_products(wm.pav_library, purchases, owned_default=True, wm=wm)
            save_library_cache(library_root(context), purchases)
            items = list(wm.pav_library)
        if not items:
            self.report({"WARNING"}, "No purchases to sync.")
            return {"CANCELLED"}
        jobs = [
            {
                "product_id": item.product_id,
                "title": item.title,
                "author": item.author,
                "thumbnail": item.thumbnail,
            }
            for item in items
            if item.product_id
        ]
        from .assets import run_mark_blend

        blender_bin = getattr(bpy.app, "binary_path", "") or ""
        script = os.path.join(os.path.dirname(__file__), "mark_assets.py")
        root = library_root(context)
        client = _client(context)
        self._sync = {
            "progress": "Starting…",
            "done": False,
            "indexed": 0,
            "failed": 0,
            "error": None,
        }

        def worker():
            indexed = 0
            failed = 0
            try:
                for i, job in enumerate(jobs, start=1):
                    self._sync["progress"] = f"Syncing {i}/{len(jobs)}: {job['title'] or job['product_id']}"
                    try:
                        dest_dir = product_cache_dir(root, job["product_id"])
                        os.makedirs(dest_dir, exist_ok=True)
                        preview_path = preview_file(dest_dir)
                        thumb = job.get("thumbnail") or ""
                        if thumb and not os.path.isfile(preview_path):
                            try:
                                client.download_to(thumb, preview_path)
                            except Exception:
                                preview_path = ""
                        saved = find_cached_asset(dest_dir)
                        if not saved:
                            saved = client.download_product(
                                job["product_id"], os.path.join(dest_dir, "download.bin")
                            )
                        preview_arg = preview_path if os.path.isfile(preview_path) else ""
                        if saved and saved.lower().endswith(".blend"):
                            if run_mark_blend(
                                blender_bin,
                                script,
                                saved,
                                title=job["title"],
                                author=job["author"],
                                preview_path=preview_arg,
                            ):
                                indexed += 1
                            else:
                                failed += 1
                        elif saved and saved.lower().endswith(".zip"):
                            extract_dir = saved + "_extracted"
                            safe_extract_zip(saved, extract_dir)
                            blends = []
                            for walk_root, _dirs, files in os.walk(extract_dir):
                                for name in files:
                                    if name.lower().endswith(".blend"):
                                        blends.append(os.path.join(walk_root, name))
                            marked_any = False
                            for blend_file in blends:
                                if run_mark_blend(
                                    blender_bin,
                                    script,
                                    blend_file,
                                    title=job["title"],
                                    author=job["author"],
                                    preview_path=preview_arg,
                                ):
                                    marked_any = True
                            if marked_any:
                                indexed += 1
                            else:
                                failed += 1
                    except Exception:
                        failed += 1
                    self._sync["indexed"] = indexed
                    self._sync["failed"] = failed
            except Exception as exc:
                self._sync["error"] = str(exc)
            self._sync["done"] = True

        self._thread = threading.Thread(target=worker, daemon=True)
        self._thread.start()
        wm.pav.status_message = f"Syncing {len(jobs)} purchase(s)…"
        wm.progress_begin(0, max(len(jobs), 1))
        self._timer = wm.event_timer_add(0.25, window=context.window)
        wm.modal_handler_add(self)
        self.report({"INFO"}, "Sync running in the background. Keep Blender open.")
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        if event.type == "ESC":
            return {"RUNNING_MODAL"}
        if event.type != "TIMER":
            return {"PASS_THROUGH"}
        state = self._sync
        context.window_manager.pav.status_message = state.get("progress") or "Syncing…"
        try:
            context.window_manager.progress_update(int(state.get("indexed") or 0))
        except Exception:
            pass
        if not state.get("done"):
            return {"PASS_THROUGH"}
        self._stop_progress(context)
        from .assets import refresh_asset_ui, show_asset_shelf

        refresh_asset_ui(context)
        show_asset_shelf(context)
        message = f"Indexed {state.get('indexed', 0)} asset file(s)"
        if state.get("failed"):
            message += f", {state.get('failed')} failed"
        if state.get("error"):
            message += f" ({state['error']})"
        context.window_manager.pav.status_message = message
        self.report({"INFO"}, message + ". Drag from the Asset Shelf or Asset Browser.")
        return {"FINISHED"}

    def _stop_progress(self, context):
        try:
            context.window_manager.progress_end()
        except Exception:
            pass
        if getattr(self, "_timer", None) is not None:
            context.window_manager.event_timer_remove(self._timer)
            self._timer = None


class PAV_OT_show_panel(Operator):
    bl_idname = "pav.show_panel"
    bl_label = "Open PolyAssetVault panel"
    bl_description = "Open the PolyAssetVault sidebar on this tab"

    tab: EnumProperty(
        items=(
            ("ACCOUNT", "Account", ""),
            ("BROWSE", "Browse", ""),
            ("LIBRARY", "Library", ""),
            ("LIST", "List", ""),
        ),
        default="ACCOUNT",
    )

    def execute(self, context):
        context.window_manager.pav.tab = self.tab
        _show_sidebar(context)
        return {"FINISHED"}


class VIEW3D_MT_pav(Menu):
    bl_label = "PolyAssetVault"
    bl_idname = "VIEW3D_MT_pav"

    def draw(self, context):
        layout = self.layout
        signed_in = _signed_in(context)
        if signed_in:
            op = layout.operator("pav.show_panel", text="Account", icon="USER")
            op.tab = "ACCOUNT"
        else:
            layout.operator("pav.login", icon="URL")
        op = layout.operator("pav.show_panel", text="Browse marketplace", icon="VIEWZOOM")
        op.tab = "BROWSE"
        op = layout.operator("pav.show_panel", text="Library", icon="ASSET_MANAGER")
        op.tab = "LIBRARY"
        layout.operator("pav.sync_asset_browser", icon="FILE_REFRESH")
        layout.operator("pav.show_asset_shelf", icon="DOWNARROW_HLT")
        layout.operator("pav.open_asset_browser", icon="WINDOW")
        layout.separator()
        op = layout.operator("pav.show_panel", text="List this file", icon="EXPORT")
        op.tab = "LIST"


def _draw_view3d_header(self, context):
    row = self.layout.row(align=True)
    row.menu("VIEW3D_MT_pav", text="PAV")


def _draw_file_import(self, context):
    self.layout.operator("pav.open_asset_browser", text="PolyAssetVault Library", icon="IMPORT")


def _draw_add_menu(self, context):
    self.layout.operator("pav.show_asset_shelf", text="PolyAssetVault", icon="ASSET_MANAGER")


CLASSES = (
    PAV_PG_tag,
    PAV_PG_product,
    PAV_PG_state,
    PAV_UL_products,
    PAV_OT_login,
    PAV_OT_logout,
    PAV_OT_refresh_account,
    PAV_OT_open_dashboard,
    PAV_OT_browse,
    PAV_OT_refresh_library,
    PAV_OT_refresh_mine,
    PAV_OT_buy,
    PAV_OT_open_listing,
    PAV_OT_import_product,
    PAV_OT_drag_import,
    PAV_OT_drop_files,
    PAV_FH_blend,
    PAV_OT_list_asset,
    PAV_OT_fill_listing,
    PAV_OT_capture_thumbnail,
    PAV_OT_pick_thumbnail,
    PAV_OT_export_listing_glb,
    PAV_OT_open_prefs,
    PAV_OT_save_prefs,
    PAV_OT_check_update,
    PAV_OT_install_update,
    PAV_OT_use_tag,
    PAV_MT_tags,
    PAV_OT_show_asset_shelf,
    PAV_OT_open_asset_browser,
    PAV_OT_sync_asset_browser,
    PAV_OT_show_panel,
    VIEW3D_MT_pav,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.WindowManager.pav = bpy.props.PointerProperty(type=PAV_PG_state)
    bpy.types.WindowManager.pav_browse = bpy.props.CollectionProperty(type=PAV_PG_product)
    bpy.types.WindowManager.pav_library = bpy.props.CollectionProperty(type=PAV_PG_product)
    bpy.types.WindowManager.pav_mine = bpy.props.CollectionProperty(type=PAV_PG_product)
    bpy.types.WindowManager.pav_tags = bpy.props.CollectionProperty(type=PAV_PG_tag)
    try:
        _remember_tags(bpy.context.window_manager, [])
    except Exception:
        pass
    bpy.types.VIEW3D_HT_header.append(_draw_view3d_header)
    bpy.types.TOPBAR_MT_file_import.append(_draw_file_import)
    bpy.types.VIEW3D_MT_add.append(_draw_add_menu)
    if _on_load_post not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_on_load_post)
    try:
        bpy.app.timers.register(_startup_bootstrap_timer, first_interval=0.2)
    except Exception:
        pass


def unregister():
    try:
        if bpy.app.timers.is_registered(_startup_bootstrap_timer):
            bpy.app.timers.unregister(_startup_bootstrap_timer)
    except Exception:
        pass
    if _on_load_post in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_on_load_post)
    bpy.types.VIEW3D_MT_add.remove(_draw_add_menu)
    bpy.types.TOPBAR_MT_file_import.remove(_draw_file_import)
    bpy.types.VIEW3D_HT_header.remove(_draw_view3d_header)
    del bpy.types.WindowManager.pav_tags
    del bpy.types.WindowManager.pav_mine
    del bpy.types.WindowManager.pav_library
    del bpy.types.WindowManager.pav_browse
    del bpy.types.WindowManager.pav
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
