import unittest
from email.message import EmailMessage

from lxml import html

from trytond.modules.electronic_mail.utils import render_attachments, render_email


class TestMailTables(unittest.TestCase):

    def test(self):
        message = EmailMessage()
        message.set_content('Order <A>\n3 units')
        self.assertIn('Order &lt;A&gt;\n3 units', render_email(message))
        message.add_alternative("""
            <html><head><style>td{color:white}</style></head>
            <body><table><tr><th colspan="2">Order</th><th>Shop</th></tr>
            <tr><td><span style="display:none">Bread</span></td>
            <td></td><td>3</td></tr></table>
            <img src="https://example.com/pixel"><img src="cid:local">
            <script>bad()</script></body></html>""", subtype='html')
        message.get_payload()[1].add_related(b'photo', maintype='image',
            subtype='png', cid='<local>')
        document = html.fromstring(render_email(message))
        self.assertEqual(document.xpath('//th/@colspan'), ['2'])
        self.assertEqual([c.text_content() for c in document.xpath('//td')],
            ['Bread', '', '3'])
        self.assertFalse(document.xpath('//script|//style|//@style'))
        self.assertEqual(document.xpath('//img/@src'), ['data:image/png;base64,cGhvdG8='])

        message = EmailMessage()
        url = 'https://example.com/' + 'a' * 150
        message.set_content('Hello ' + url)
        document = html.fromstring(render_email(message))
        self.assertEqual(document.xpath('//label/span[last()]/text()'), [url])
        preview = render_attachments([
                {'filename': '<b>order.TXT', 'data': b'N\xba   123  <script>bad()</script>'},
                {'filename': 'more.csv', 'data': 'cafè'.encode()},
                {'filename': 'other.pdf', 'data': b'other'}])
        document = html.fromstring(preview.decode())
        self.assertEqual(document.xpath('//summary/text()'), ['<b>order.TXT', 'more.csv'])
        self.assertEqual(document.xpath('//pre/text()'),
            ['Nº   123  <script>bad()</script>', 'cafè'])
        self.assertFalse(document.xpath('//script|//b'))
        self.assertIn('other.pdf', document.text_content())
