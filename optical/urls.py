from django.urls import path

from . import views

app_name = "optical"

urlpatterns = [
    path("", views.optical_dashboard, name="dashboard"),
    path("renewals/", views.renewal_worklist, name="renewal_worklist"),
    path("collections/<int:pk>/print/", views.collection_record_print, name="collection_print"),
    path("collections/<int:pk>/correct-date/", views.collection_date_correct, name="collection_date_correct"),
    path("orders/", views.order_list, name="order_list"),
    path("orders/from-prescription/<int:prescription_pk>/", views.order_create, name="order_create"),
    path("orders/<int:pk>/", views.order_detail, name="order_detail"),
    path("orders/<int:pk>/edit/", views.order_edit, name="order_edit"),
    path("orders/<int:pk>/pairs/add/", views.order_item_add, name="order_item_add"),
    path("pairs/<int:pk>/remove/", views.order_item_remove, name="order_item_remove"),
    path("orders/<int:pk>/confirm/", views.order_confirm, name="order_confirm"),
    path("orders/<int:pk>/transition/<str:new_status>/", views.order_transition, name="order_transition"),
    path("orders/<int:pk>/production/", views.order_production, name="order_production"),
    path("orders/<int:pk>/quality-check/", views.order_quality_check, name="order_quality_check"),
    path("orders/<int:pk>/collect/", views.order_collect, name="order_collect"),
    path("orders/<int:pk>/cancel/", views.order_cancel, name="order_cancel"),
    path("frames/", views.frame_list, name="frame_list"),
    path("frames/new/", views.frame_create, name="frame_create"),
    path("frames/search/", views.frame_search, name="frame_search"),
    path("inventory/adjust/", views.stock_adjust, name="stock_adjust"),
    path("inventory/movements/", views.stock_movements, name="stock_movements"),
    path("lenses/", views.lens_list, name="lens_list"),
    path("lenses/new/", views.lens_create, name="lens_create"),
    path("features/new/", views.feature_create, name="feature_create"),
    path("labs/", views.lab_list, name="lab_list"),
    path("labs/new/", views.lab_create, name="lab_create"),
]
