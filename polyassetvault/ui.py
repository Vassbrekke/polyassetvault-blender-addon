"""N-panel: Account, Browse, Library, List."""

from __future__ import annotations

import bpy
from bpy.types import Panel

from .prefs import get_prefs


def _preview_icon(layout, icon_value: int) -> None:
    if not icon_value:
        return
    draw = getattr(layout, "template_icon", None)
    if callable(draw):
        draw(icon_value=icon_value, scale=6.0)


def _need_signin(layout) -> None:
    box = layout.box()
    box.label(text="Sign in to continue", icon="INFO")
    box.operator("pav.login", icon="URL", text="Sign in with browser")
    box.label(text="Checkout stays on the website.")


class PAV_PT_main(Panel):
    bl_label = "PolyAssetVault"
    bl_idname = "PAV_PT_main"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "PolyAssetVault"

    def draw(self, context):
        layout = self.layout
        state = context.window_manager.pav
        prefs = get_prefs(context)
        signed_in = bool(prefs.get_token())

        layout.row().prop(state, "tab", expand=True)
        if state.status_message:
            layout.label(text=state.status_message, icon="INFO")

        if state.tab == "ACCOUNT":
            self._draw_account(layout, context, state, signed_in)
        elif state.tab == "BROWSE":
            self._draw_browse(layout, context, signed_in)
        elif state.tab == "LIBRARY":
            self._draw_library(layout, context, signed_in)
        else:
            self._draw_list(layout, context, signed_in)

    def _draw_account(self, layout, context, state, signed_in):
        box = layout.box()
        if signed_in:
            box.label(text=state.account_name or "Signed in", icon="USER")
            if state.account_type:
                box.label(text=f"Role: {state.account_type}")
            if state.account_loaded and not state.creator_access:
                if state.creator_request_status == "pending":
                    box.label(text="Creator application pending approval")
                else:
                    box.label(text="Apply on the website to list assets")
            elif state.account_loaded:
                box.label(
                    text="Payouts connected" if state.stripe_connected else "Connect Stripe on the website to sell"
                )
            row = box.row(align=True)
            row.operator("pav.refresh_account", icon="FILE_REFRESH", text="Refresh")
            row.operator("pav.open_dashboard", icon="URL", text="Website")
            row.operator("pav.logout", icon="QUIT", text="Sign out")
        else:
            box.label(text="Not signed in")
            box.operator("pav.login", icon="URL", text="Sign in with browser")
            box.label(text="Opens polyassetvault.com. Cards stay on the site.")

        folder = layout.box()
        folder.label(text="Download folder")
        folder.prop(get_prefs(context), "download_dir", text="")
        row = folder.row(align=True)
        row.operator("pav.save_prefs", icon="FILE_TICK", text="Save")
        row.operator("pav.open_prefs", icon="PREFERENCES", text="All settings")

        from .api import ADDON_VERSION, is_newer_version

        upd = layout.box()
        upd.label(text=f"Addon {ADDON_VERSION}")
        latest = (state.update_latest or "").strip()
        newer = bool(latest and is_newer_version(latest, ADDON_VERSION))
        if newer:
            upd.label(text=f"Update {latest} is available")
        elif latest:
            upd.label(text="This is the latest release")
        row = upd.row(align=True)
        row.operator("pav.check_update", icon="FILE_REFRESH", text="Check for update")
        if newer:
            row.operator("pav.install_update", icon="IMPORT", text="Install update")

    def _draw_browse(self, layout, context, signed_in):
        if not signed_in:
            _need_signin(layout)
            return
        state = context.window_manager.pav
        col = layout.column(align=True)
        col.prop(state, "search", text="", icon="VIEWZOOM")
        col.prop(state, "category", text="")
        col.operator("pav.browse", icon="VIEWZOOM", text="Search")
        browse_items = context.window_manager.pav_browse
        if not browse_items:
            layout.label(text="No results yet. Search the catalog.", icon="INFO")
            return
        layout.template_list(
            "PAV_UL_products",
            "browse",
            context.window_manager,
            "pav_browse",
            state,
            "browse_index",
            rows=8,
        )
        item = browse_items[min(max(state.browse_index, 0), len(browse_items) - 1)]
        from . import thumbs
        from .operators import _preview_path

        icon_value = thumbs.icon_id(item.product_id, _preview_path(context, item.product_id))
        box = layout.box()
        _preview_icon(box, icon_value)
        box.label(text=item.title)
        if item.author:
            box.label(text=item.author)
        if item.short_description:
            box.label(text=item.short_description)
        price = "Free" if item.price <= 0 else f"{item.currency} {item.price:g}"
        box.label(text="Owned" if item.owned else price)
        row = box.row(align=True)
        if item.owned:
            imp = row.operator("pav.import_product", text="Import", icon="IMPORT")
            imp.source = "BROWSE"
            imp.product_id = item.product_id
            place = row.operator("pav.drag_import", text="Place in View", icon="CURSOR")
            place.product_id = item.product_id
            place.title = item.title
        else:
            op = row.operator("pav.buy", icon="URL", text="Buy on website")
            op.source = "BROWSE"
            box.label(text="After paying, refresh Library.")

    def _draw_library(self, layout, context, signed_in):
        if not signed_in:
            _need_signin(layout)
            return
        state = context.window_manager.pav
        layout.label(text="Import, Place in View, or drag from the Asset Shelf.")
        layout.prop(state, "import_mode", expand=True)
        row = layout.row(align=True)
        row.operator("pav.refresh_library", icon="FILE_REFRESH", text="Refresh")
        row.operator("pav.sync_asset_browser", icon="ASSET_MANAGER", text="Sync shelf")
        row = layout.row(align=True)
        row.operator("pav.show_asset_shelf", icon="DOWNARROW_HLT", text="Asset Shelf")
        row.operator("pav.open_asset_browser", icon="WINDOW", text="Asset Browser")
        library = context.window_manager.pav_library
        if not library:
            empty = layout.box()
            empty.label(text="No purchases loaded yet.", icon="INFO")
            empty.operator("pav.refresh_library", icon="FILE_REFRESH", text="Load library")
            return
        layout.template_list(
            "PAV_UL_products",
            "library",
            context.window_manager,
            "pav_library",
            state,
            "library_index",
            rows=8,
        )
        idx = min(max(state.library_index, 0), len(library) - 1)
        item = library[idx]
        from . import thumbs
        from .operators import _preview_path

        icon_value = thumbs.icon_id(item.product_id, _preview_path(context, item.product_id))
        box = layout.box()
        _preview_icon(box, icon_value)
        box.label(text=item.title)
        if item.author:
            box.label(text=item.author)
        row = box.row(align=True)
        imp = row.operator("pav.import_product", text="Import", icon="IMPORT")
        imp.source = "LIBRARY"
        imp.product_id = item.product_id
        place = row.operator("pav.drag_import", text="Place in View", icon="CURSOR")
        place.product_id = item.product_id
        place.title = item.title
        op_buy = box.operator("pav.buy", text="Open on site", icon="URL")
        op_buy.source = "LIBRARY"

    def _draw_list(self, layout, context, signed_in):
        if not signed_in:
            _need_signin(layout)
            return
        state = context.window_manager.pav
        if state.account_loaded and not state.creator_access:
            notice = layout.box()
            if state.creator_request_status == "pending":
                notice.label(text="Creator application pending approval.", icon="INFO")
            else:
                notice.label(text="Creator access required to list assets.", icon="ERROR")
            row = notice.row(align=True)
            row.operator("pav.refresh_account", icon="FILE_REFRESH", text="Refresh")
            row.operator("pav.open_dashboard", icon="URL", text="Apply on website")
            return

        layout.label(text="1. Thumbnail  ·  2. Details  ·  3. Upload")
        thumb = layout.box()
        thumb.label(text="1. Thumbnail")
        from . import thumbs
        from .api import is_png_file

        icon_value = thumbs.icon_id("listing_thumb", state.listing_thumb_file, rev=state.listing_thumb_rev)
        if icon_value:
            _preview_icon(thumb, icon_value)
        elif is_png_file(state.listing_thumb_file):
            thumb.label(text="PNG ready", icon="IMAGE_DATA")
        else:
            thumb.label(text="Capture the viewport or pick a PNG.", icon="INFO")
        thumb.prop(state, "listing_thumb_source", text="")
        row = thumb.row(align=True)
        row.operator("pav.capture_thumbnail", icon="RENDER_STILL", text="Capture")
        row.operator("pav.pick_thumbnail", icon="FILEBROWSER", text="Pick image")

        details = layout.box()
        details.label(text="2. Details")
        col = details.column(align=True)
        col.prop(state, "listing_title")
        col.prop(state, "listing_short")
        desc = getattr(details, "textbox", None)
        if callable(desc):
            details.textbox(state, "listing_description", placeholder="Description")
        else:
            col.prop(state, "listing_description")
        col.prop(state, "listing_tags")
        row = details.row(align=True)
        row.menu("PAV_MT_tags", text="Existing tags", icon="BOOKMARKS")
        from .api import suggest_tags

        known = [item.name for item in context.window_manager.pav_tags]
        suggestions = suggest_tags(state.listing_tags, known, limit=4)
        if suggestions:
            sug = details.column(align=True)
            row = sug.row(align=True)
            for i, tag in enumerate(suggestions):
                if i and i % 2 == 0:
                    row = sug.row(align=True)
                op = row.operator("pav.use_tag", text=tag)
                op.tag = tag
        if not state.stripe_connected:
            details.label(text="No Stripe connected — only free listings (price 0).", icon="INFO")
        row = details.row(align=True)
        row.enabled = bool(state.stripe_connected)
        row.prop(state, "listing_price")
        row.prop(state, "listing_currency", text="")
        col = details.column(align=True)
        col.prop(state, "listing_category")
        col.prop(state, "listing_license")
        col.prop(state, "listing_status")
        col.prop(state, "listing_scope")
        details.operator("pav.fill_listing", icon="FILE_REFRESH", text="Fill from scene")
        if state.listing_hint:
            details.label(text=state.listing_hint, icon="INFO")

        extra = layout.box()
        extra.prop(state, "listing_show_advanced", text="Scene details and 3D preview")
        if state.listing_show_advanced:
            from .api import is_glb_file

            if is_glb_file(state.listing_glb_file):
                extra.label(text="GLB ready — included when you upload.", icon="CHECKMARK")
            else:
                extra.label(text="Optional GLB for the website 3D viewer.")
            extra.operator("pav.export_listing_glb", icon="MESH_CUBE")
            col = extra.column(align=True)
            col.prop(state, "listing_polygon")
            row = extra.row(align=True)
            row.prop(state, "listing_rigged")
            row.prop(state, "listing_animated")
            row = extra.row(align=True)
            row.prop(state, "listing_uv")
            row.prop(state, "listing_render_ready")
            row.prop(state, "listing_lods")
            col = extra.column(align=True)
            col.prop(state, "listing_texture")
            col.prop(state, "listing_pbr")
            col.prop(state, "listing_engine")
            col.prop(state, "listing_video")

        upload = layout.row()
        upload.scale_y = 1.3
        upload.enabled = (not state.account_loaded) or bool(state.creator_access)
        upload.operator("pav.list_asset", icon="EXPORT", text="3. Upload listing")
        layout.separator()
        layout.operator("pav.refresh_mine", icon="FILE_REFRESH", text="Refresh my listings")
        if context.window_manager.pav_mine:
            layout.template_list(
                "PAV_UL_products",
                "mine",
                context.window_manager,
                "pav_mine",
                state,
                "mine_index",
                rows=4,
            )
            layout.operator("pav.open_listing", icon="URL")
        else:
            layout.label(text="Your listings appear here after Refresh.")


class FILEBROWSER_PT_pav(Panel):
    bl_label = "PolyAssetVault"
    bl_idname = "FILEBROWSER_PT_pav"
    bl_space_type = "FILE_BROWSER"
    bl_region_type = "TOOLS"
    bl_category = "PolyAssetVault"

    @classmethod
    def poll(cls, context):
        space = context.space_data
        return bool(space and getattr(space, "browse_mode", None) == "ASSETS")

    def draw(self, context):
        layout = self.layout
        prefs = get_prefs(context)
        if not prefs.get_token():
            layout.label(text="Sign in from the 3D View N-panel first.")
            layout.operator("pav.login", icon="URL", text="Sign in with browser")
            return
        layout.label(text="Library: PolyAssetVault")
        layout.operator("pav.sync_asset_browser", icon="FILE_REFRESH", text="Sync purchases")
        layout.operator("pav.show_asset_shelf", icon="DOWNARROW_HLT", text="Show Asset Shelf")
        layout.label(text="Drag thumbnails into the 3D View.")


CLASSES = (PAV_PT_main, FILEBROWSER_PT_pav)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
