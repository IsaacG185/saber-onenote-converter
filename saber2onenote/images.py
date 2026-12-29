"""Rasterise images, PDF pages, SVGs and paper patterns."""

import io
import math

from PIL import Image as PILImage
from PIL import ImageDraw, ImageOps

MAX_SIDE = 4000  # pixels; keeps odd inputs from exhausting memory
PATTERN_BLUE, PATTERN_RED = (33, 150, 243, 51), (244, 67, 54, 51)


class ImageError(Exception):
    pass


def natural_size(image):
    """Width and height of an image in its own units."""
    try:
        if image.extension == ".pdf":
            pdf, page = _open_pdf(image)
            try:
                return page.get_size()
            finally:
                pdf.close()
        if image.extension == ".svg":
            return PILImage.open(io.BytesIO(_svg(image))).size
        with PILImage.open(io.BytesIO(image.data)) as im:
            w, h = im.size
            return (h, w) if im.getexif().get(0x0112, 1) in (5, 6, 7, 8) else (w, h)
    except ImageError:
        raise
    except Exception as e:
        raise ImageError(f"a {image.extension} image could not be read ({e})") from e


def render(image, width, height):
    """Return the image as RGBA, stretched to width x height pixels at most."""
    width = min(MAX_SIDE, max(1, round(width)))
    height = min(MAX_SIDE, max(1, round(height)))
    try:
        if image.extension == ".pdf":
            pdf, page = _open_pdf(image)
            try:
                w, h = page.get_size()
                im = page.render(scale=max(width / w, height / h)).to_pil()
            finally:
                pdf.close()
        elif image.extension == ".svg":
            im = PILImage.open(io.BytesIO(_svg(image, width)))
        else:
            im = ImageOps.exif_transpose(PILImage.open(io.BytesIO(image.data)))
            im = _to_srgb(im)
            # Never blow a small picture up: OneNote scales it for display.
            shrink = min(1, max(im.width / width, im.height / height))
            width, height = max(1, round(width * shrink)), max(1, round(height * shrink))
        im = im.convert("RGBA")
        if im.size != (width, height):
            im = im.resize((width, height), PILImage.LANCZOS)
        return im
    except ImageError:
        raise
    except Exception as e:
        raise ImageError(f"a {image.extension} image could not be read ({e})") from e


def _to_srgb(im):
    profile = im.info.get("icc_profile")
    if not profile or im.mode not in ("RGB", "RGBA", "CMYK"):
        return im
    from PIL import ImageCms

    try:
        return ImageCms.profileToProfile(
            im,
            ImageCms.ImageCmsProfile(io.BytesIO(profile)),
            ImageCms.createProfile("sRGB"),
            outputMode="RGBA" if im.mode == "RGBA" else "RGB",
        )
    except ImageCms.PyCMSError:
        return im


def _open_pdf(image):
    import pypdfium2

    pdf = pypdfium2.PdfDocument(image.data)
    if not 0 <= image.pdf_page < len(pdf):
        pdf.close()
        raise ImageError(f"the attached PDF has no page {image.pdf_page + 1}")
    return pdf, pdf[image.pdf_page]


def _svg(image, width=None):
    import resvg_py

    return bytes(
        resvg_py.svg_to_bytes(svg_string=image.data.decode("utf-8", "replace"), width=width)
    )


def fit_background(natural, page, fit):
    """Place a background like Flutter's BoxFit. Returns (x, y, width, height)."""
    (nw, nh), (pw, ph) = natural, page
    if fit == 0:  # fill
        return 0, 0, pw, ph
    scale = {
        2: max(pw / nw, ph / nh),  # cover
        3: pw / nw,  # fitWidth
        4: ph / nh,  # fitHeight
        5: 1,  # none
        6: min(1, pw / nw, ph / nh),  # scaleDown
    }.get(fit, min(pw / nw, ph / nh))  # contain
    w, h = nw * scale, nh * scale
    return (pw - w) / 2, (ph - h) / 2, w, h


def encode(im, quality):
    """PNG or JPEG, whichever is smaller. Returns (bytes, mime type)."""
    png = io.BytesIO()
    im.save(png, "PNG")
    if im.getextrema()[3][0] < 255:
        return png.getvalue(), "image/png"
    jpeg = io.BytesIO()
    im.convert("RGB").save(jpeg, "JPEG", quality=quality)
    best = min((png.getvalue(), "image/png"), (jpeg.getvalue(), "image/jpeg"),
               key=lambda pair: len(pair[0]))
    return best


def paper(page, color, pattern, line_height, thickness, pixels_per_unit):
    """Draw a page's coloured, ruled, squared or dotted paper."""
    k = pixels_per_unit
    size = (max(1, round(page.width * k)), max(1, round(page.height * k)))
    base = PILImage.new("RGBA", size, (color >> 16 & 255, color >> 8 & 255, color & 255, 255))
    marks = PILImage.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(marks)
    for x1, y1, x2, y2, ink in _pattern(pattern, page.width, page.height, line_height):
        if (x1, y1) == (x2, y2):
            r = thickness * 4 / 3
            draw.ellipse([(x1 - r) * k, (y1 - r) * k, (x1 + r) * k, (y1 + r) * k], fill=ink)
        else:
            draw.line([x1 * k, y1 * k, x2 * k, y2 * k], fill=ink,
                      width=max(1, round(thickness * k)))
    base.alpha_composite(marks)
    return base


def _pattern(name, w, h, lh):
    """Yield (x1, y1, x2, y2, colour); equal end points mean a dot."""
    lh = max(lh, 4)

    def steps(start, stop):
        return (start + i * lh for i in range(max(0, math.ceil((stop - start) / lh))))

    blue, red = PATTERN_BLUE, PATTERN_RED
    if name in ("college", "college-rtl", "lined", "grid"):
        for y in steps(lh * 2, h):
            yield 0, y, w, y, blue
        if name == "college":
            yield lh * 2, 0, lh * 2, h, red
        elif name == "college-rtl":
            yield w - lh * 2, 0, w - lh * 2, h, red
        elif name == "grid":
            for x in steps(0, w):
                yield x, lh * 2, x, h, blue
    elif name == "dots":
        for y in steps(lh * 2, h + 1):
            for x in steps(0, w + 1):
                yield x, y, x, y, blue
    elif name in ("staffs", "tablature"):
        spaces = 4 if name == "staffs" else 5
        top = lh * 2
        while top + lh * spaces < h:
            for i in range(spaces + 1):
                yield lh, top + lh * i, w - lh, top + lh * i, blue
            for x in (lh, w - lh):
                yield x, top, x, top + lh * spaces, blue
            top += lh * (spaces + 3)
    elif name == "cornell":
        yield lh, lh * 2, w / 2 - lh / 2, lh * 2, blue
        yield w / 2 + lh / 2, lh * 2, w - lh, lh * 2, blue
        yield lh, lh * 3, w - lh, lh * 3, blue
        for y in steps(lh * 5, h * 0.7):
            yield w * 0.35, y, w - lh, y, blue
