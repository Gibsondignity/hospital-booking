from django.contrib import admin

from .models import (
    CollectionRecord,
    Frame,
    FrameCategory,
    InventoryMovement,
    LensFeature,
    LensProduct,
    OpticalLab,
    OpticalOrder,
    OpticalOrderItem,
    OpticalOrderItemFeature,
    OpticalOrderStatusHistory,
    QualityCheck,
)


@admin.register(Frame)
class FrameAdmin(admin.ModelAdmin):
    list_display = ("sku", "brand", "name", "category", "selling_price", "quantity_in_stock", "reorder_level", "is_active")
    search_fields = ("sku", "brand", "model_name", "name")
    list_filter = ("category", "frame_type", "is_active")
    readonly_fields = ("quantity_in_stock",)


@admin.register(LensProduct)
class LensProductAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "lens_type", "material", "refractive_index", "selling_price", "is_active")
    search_fields = ("code", "name", "material")
    filter_horizontal = ("available_features",)


@admin.register(OpticalOrder)
class OpticalOrderAdmin(admin.ModelAdmin):
    list_display = ("order_number", "patient", "order_date", "status", "assigned_optician", "expected_ready_date", "total")
    search_fields = ("order_number", "patient__patient_number", "patient__first_name", "patient__last_name")
    list_filter = ("status", "priority", "production_mode")
    readonly_fields = ("order_number", "subtotal", "discount_amount", "total")


admin.site.register(FrameCategory)
admin.site.register(LensFeature)
admin.site.register(OpticalLab)
admin.site.register(OpticalOrderItem)
admin.site.register(OpticalOrderItemFeature)
admin.site.register(InventoryMovement)
admin.site.register(OpticalOrderStatusHistory)
admin.site.register(QualityCheck)
admin.site.register(CollectionRecord)
