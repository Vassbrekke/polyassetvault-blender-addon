"""Run inside background Blender: mark assets, apply marketplace preview, save.

Invoked as: blender --factory-startup --background file.blend --python mark_assets.py
Env: PAV_TITLE, PAV_AUTHOR, PAV_CATALOG_ID, PAV_PREVIEW
"""

import os
import bpy

TITLE = os.environ.get("PAV_TITLE", "")
AUTHOR = os.environ.get("PAV_AUTHOR", "")
CATALOG = os.environ.get("PAV_CATALOG_ID", "")
PREVIEW = os.environ.get("PAV_PREVIEW", "")

SKIP_OBJECT_TYPES = {"CAMERA", "LIGHT", "SPEAKER", "LATTICE"}
RENDERABLE_TYPES = {"MESH", "CURVE", "SURFACE", "META", "FONT", "VOLUME", "GPENCIL", "GREASEPENCIL"}


def _ensure_renderable(objects) -> None:
    renderable = [obj for obj in objects if getattr(obj, "type", "") in RENDERABLE_TYPES]
    if renderable and all(getattr(obj, "hide_render", False) for obj in renderable):
        for obj in renderable:
            try:
                obj.hide_render = False
            except Exception:
                pass


def _ensure_collection_visible(coll) -> None:
    for item in [coll] + list(getattr(coll, "children_recursive", ())):
        try:
            item.hide_render = False
        except Exception:
            pass
        try:
            item.hide_viewport = False
        except Exception:
            pass
    _ensure_renderable(list(getattr(coll, "all_objects", ())))


def _apply_meta(id_block) -> None:
    data = getattr(id_block, "asset_data", None)
    if data is None:
        return
    if TITLE:
        try:
            data.description = TITLE[:255]
        except Exception:
            pass
    if AUTHOR:
        try:
            data.author = AUTHOR[:64]
        except Exception:
            pass
    if CATALOG:
        try:
            data.catalog_id = CATALOG
        except Exception:
            pass


def _apply_preview(id_block) -> None:
    if not PREVIEW or not os.path.isfile(PREVIEW):
        return
    try:
        with bpy.context.temp_override(id=id_block):
            bpy.ops.ed.lib_id_load_custom_preview(filepath=PREVIEW)
        return
    except Exception:
        pass
    try:
        img = bpy.data.images.load(PREVIEW, check_existing=True)
        try:
            img.scale(256, 256)
        except Exception:
            pass
        preview = id_block.preview_ensure()
        width, height = img.size[0], img.size[1]
        if width < 1 or height < 1:
            return
        preview.image_size = [width, height]
        preview.image_pixels_float = list(img.pixels)
    except Exception:
        pass


def _mark(id_block) -> bool:
    try:
        id_block.asset_mark()
    except Exception:
        return False
    _apply_meta(id_block)
    _apply_preview(id_block)
    return True


def _top_level_collections():
    all_cols = [
        coll
        for coll in list(bpy.data.collections)
        if coll.name not in {"Scene Collection", "Master Collection"}
    ]
    child_cols = set()
    for coll in all_cols:
        child_cols.update(getattr(coll, "children_recursive", ()))
    return [coll for coll in all_cols if coll not in child_cols and list(getattr(coll, "all_objects", ()))]


marked = 0
top_cols = _top_level_collections()
if len(top_cols) == 1 and top_cols[0].name == "Collection" and TITLE:
    try:
        top_cols[0].name = TITLE[:63]
    except Exception:
        pass
for coll in top_cols:
    _ensure_collection_visible(coll)
    if _mark(coll):
        marked += 1

if marked == 0:
    candidates = [obj for obj in list(bpy.data.objects) if obj.type not in SKIP_OBJECT_TYPES]
    if len(candidates) > 1:
        group = bpy.data.collections.new((TITLE or "Asset")[:63])
        try:
            bpy.context.scene.collection.children.link(group)
        except Exception:
            pass
        for obj in candidates:
            try:
                group.objects.link(obj)
            except RuntimeError:
                pass
        _ensure_collection_visible(group)
        if _mark(group):
            marked += 1
    elif len(candidates) == 1:
        _ensure_renderable(candidates)
        if _mark(candidates[0]):
            marked += 1

if marked == 0:
    all_objs = list(bpy.data.objects)
    _ensure_renderable(all_objs)
    for obj in all_objs:
        if _mark(obj):
            marked += 1

bpy.ops.wm.save_mainfile()
print(f"PAV_MARKED={marked}")
