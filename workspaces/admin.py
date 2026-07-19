from django.contrib import admin

from .models import AutomationPolicy, AutomationRun, AuditEvent, Membership, Notification, NotificationDelivery, Organization, Workspace


admin.site.register(Organization)
admin.site.register(Workspace)
admin.site.register(Membership)
admin.site.register(AuditEvent)
admin.site.register(Notification)
admin.site.register(NotificationDelivery)
admin.site.register(AutomationPolicy)
admin.site.register(AutomationRun)
