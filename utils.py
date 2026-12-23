import base64
import re
from html import escape

import bleach
from lxml import etree, html


def render_attachments(attachments):
    if not attachments:
        return
    parts = ["""<!doctype html><meta charset="utf-8">
        <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
        <style>
        body {margin:4px; color:#243b50; font:14px/1.5 sans-serif}
        div, summary {padding:6px; overflow-wrap:anywhere; border-bottom:1px solid #dde5ec}
        summary {cursor:pointer; color:#235b87; background:#edf4fa}
        pre {font:clamp(11px,2vw,14px)/1.5 monospace; margin:8px 0; tab-size:4}
        </style>"""]
    for attachment in attachments:
        name = escape(attachment['filename'])
        data = attachment['data']
        if not name.lower().endswith(('.txt', '.csv', '.log', '.tsv')):
            parts.append(f'<div>{name}</div>')
            continue
        if data.startswith((b'\xff\xfe', b'\xfe\xff')):
            text = data.decode('utf-16', errors='replace')
        elif b'\x00' in data:
            parts.append(f'<div>{name}</div>')
            continue
        else:
            try:
                text = data.decode('utf-8-sig')
            except UnicodeDecodeError:
                text = data.decode('cp1252', errors='replace')
        parts.append(f'<details open><summary>{name}</summary>'
            f'<pre>{escape(text)}</pre></details>')
    return ''.join(parts).encode('utf-8')


def render_email(eml):
    body = eml.get_body(['html', 'plain'])
    if not body:
        return ''
    payload = body.get_payload(decode=True) or b''
    try:
        text = payload.decode(body.get_content_charset() or 'utf-8')
    except (UnicodeError, LookupError):
        text = payload.decode('utf-8', errors='replace')
    if body.get_content_type() == 'text/plain':
        # Keep the original in Body Plain. Long tracking URLs can occupy
        # several lines even in a short message.
        chunks = re.split(r'(https?://[^\s<>]{90,})', text)
        for i, chunk in enumerate(chunks):
            if i % 2:
                chunks[i] = ('<label class="long-url"><input type="checkbox">'
                    f'<span>{escape(chunk[:45])}…</span>'
                    f'<span>{escape(chunk)}</span></label>')
            else:
                chunks[i] = escape(chunk)
        return '<div class="plain">' + ''.join(chunks) + '</div>'

    # Keep the original cells (including blanks) but never Outlook's CSS.
    try:
        document = html.document_fromstring(text.encode('utf-8'),
            parser=html.HTMLParser(encoding='utf-8', no_network=True))
    except etree.ParserError:
        return ''
    etree.strip_elements(document, 'head', 'script', 'style', 'title',
        'iframe', 'object', 'template', with_tail=False)
    images = {}
    for part in eml.walk():
        cid = part.get('Content-ID')
        mime = part.get_content_type()
        if cid and mime in {'image/png', 'image/jpeg', 'image/gif', 'image/webp'}:
            images['cid:' + cid.strip('<>')] = part

    tags = set(bleach.sanitizer.ALLOWED_TAGS).union({
            'div', 'img', 'br', 'p', 'pre', 'span', 'table', 'caption',
            'thead', 'tbody', 'tfoot', 'tr', 'th', 'td', 'hr'})
    attributes = dict(bleach.sanitizer.ALLOWED_ATTRIBUTES,
        div=['dir'], img=['src', 'alt', 'width', 'height'],
        td=['rowspan', 'colspan'], th=['rowspan', 'colspan'])
    clean = bleach.clean(html.tostring(document, encoding='unicode'),
        tags=tags, attributes=attributes,
        protocols=set(bleach.ALLOWED_PROTOCOLS) | {'cid'}, strip=True)
    # Resolve only embedded images. Never fetch remote tracking pixels.
    fragment = html.fragment_fromstring(bleach.linkify(clean), create_parent='div')
    for image in fragment.iter('img'):
        part = images.get(image.attrib.pop('src', ''))
        if part:
            data = base64.b64encode(part.get_payload(decode=True) or b'')
            image.set('src', 'data:%s;base64,%s' % (
                    part.get_content_type(), data.decode('ascii')))
    return html.tostring(fragment, encoding='unicode')
