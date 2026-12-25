"""What error reports may show (platform.md section 9)."""

from django.views.debug import SafeExceptionReporterFilter


class MaskPost(SafeExceptionReporterFilter):
    """Reports say which fields were posted, never what was in them: passwords, keys, numbers."""

    def get_post_parameters(self, request):
        if request is None:
            return {}
        masked = request.POST.copy()
        for name in masked:
            masked[name] = self.cleansed_substitute
        return masked
