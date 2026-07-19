from django.contrib import admin

from .models import CabinetProduct, MarketplaceCabinet, Product, ProductSnapshot, ProductVariant, SyncState


admin.site.register(MarketplaceCabinet)
admin.site.register(Product)
admin.site.register(CabinetProduct)
admin.site.register(ProductVariant)
admin.site.register(ProductSnapshot)
admin.site.register(SyncState)

