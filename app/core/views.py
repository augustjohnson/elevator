import html

import markdown
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, render
from django.utils.safestring import mark_safe

from .models import Report


def render_markdown(text):
    """Markdown with every bit of HTML in it escaped first: reports carry text
    from the network, such as device names anyone can choose."""
    return mark_safe(markdown.markdown(html.escape(text, quote=False), extensions=["tables"]))


@login_required
def report_list(request):
    return render(request, "core/report_list.html", {"reports": Report.objects.all()[:100]})


@login_required
def report_detail(request, pk):
    report = get_object_or_404(Report, pk=pk)
    return render(request, "core/report_detail.html", {"report": report, "body": render_markdown(report.body)})
