"""Run a GTK print dialog in the applicant's desktop session."""
from pathlib import Path
import sys

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Poppler", "0.18")
gi.require_foreign("cairo")
from gi.repository import Gtk, Poppler


def draw_page(operation, context, number, document):
    page = document.get_page(number)
    width, height = page.get_size()
    scale = min(1, context.get_width() / width, context.get_height() / height)
    cairo = context.get_cairo_context()
    cairo.save()
    cairo.scale(scale, scale)
    page.render_for_printing(cairo)
    cairo.restore()


def main():
    if len(sys.argv) != 2 or not Gtk.init_check()[0]:
        return 2
    document = Poppler.Document.new_from_file(Path(sys.argv[1]).resolve().as_uri(), None)
    if not document.get_n_pages():
        return 2
    operation = Gtk.PrintOperation()
    operation.set_unit(Gtk.Unit.POINTS)
    operation.set_job_name("Material aid application")
    operation.set_n_pages(document.get_n_pages())
    operation.connect("draw-page", draw_page, document)
    result = operation.run(Gtk.PrintOperationAction.PRINT_DIALOG, None)
    settings = operation.get_print_settings()
    queued = result == Gtk.PrintOperationResult.APPLY and settings and not settings.has_key("output-uri")
    return 0 if queued else 1


if __name__ == "__main__":
    sys.exit(main())
