# This file is part of electronic_mail module for Tryton.
# The COPYRIGHT file at the top level of this repository contains
# the full copyright notices and license terms.
import chardet
import mimetypes
import re
from datetime import datetime, timezone
from email import message_from_bytes
from email.utils import parsedate_to_datetime, getaddresses, formataddr
from email.header import decode_header, make_header
import email.policy
from sys import getsizeof

from sql import Null
from trytond import backend
from trytond.model import ModelView, ModelSQL, fields
from trytond.pool import Pool
from trytond.pyson import Bool, Eval
from trytond.wizard import Button, StateView, Wizard
from trytond.i18n import gettext
from trytond.exceptions import UserError
from trytond.transaction import Transaction
from trytond.tools.email_ import validate_email, EmailNotValidError

from . import utils


EMAIL_DEFAULT_POLICY = email.policy.default

def _make_header(data, charset='utf-8'):
    return str(make_header([(data or "", charset)]))


def _decode_header(data):
    if data is None:
        return
    decoded_headers = decode_header(data)
    headers = []
    for decoded_str, charset in decoded_headers:
        if not isinstance(decoded_str, str):
            if charset and not charset.startswith('unknown'):
                headers.append(str(decoded_str, charset))
            else:
                headers.append(str(decoded_str, 'utf8'))
        else:
            headers.append(decoded_str)
    return " ".join(headers)


def _decode_body(part):
    charset = str(part.get_content_charset())
    payload = part.get_payload(decode=True)
    if not payload:
        return ''
    if not charset or charset == 'None':
        charset = chardet.detect(payload).get('encoding')
    try:
        return payload.decode(charset or 'utf-8').strip()
    except UnicodeDecodeError:
        return ''


def parse_mail_date(value):
    """Return a naive UTC datetime, or None for an unusable Date header.

    RFC 2822 -0000 timestamps and headers without an offset are interpreted as
    UTC, independently of the server timezone.
    """
    if not value:
        return None
    try:
        date = parsedate_to_datetime(str(value))
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        return date.astimezone(timezone.utc).replace(tzinfo=None)
    except (TypeError, ValueError, OverflowError):
        return None


class Mailbox(ModelSQL, ModelView):
    "Mailbox"
    __name__ = "electronic.mail.mailbox"

    name = fields.Char('Name', required=True)
    company = fields.Many2One('company.company', 'Company')


class ElectronicMail(ModelSQL, ModelView):
    "E-mail"
    __name__ = 'electronic.mail'
    _order_name = 'date'

    mailbox = fields.Many2One('electronic.mail.mailbox', 'Mailbox',
        required=True)
    from_ = fields.Char('From', required=True)
    sender = fields.Char('Sender')
    to = fields.Char('To')
    cc = fields.Char('CC')
    bcc = fields.Char('BCC')
    date = fields.DateTime('Date')
    subject = fields.Char('Subject')
    body = fields.Function(fields.Text('Body'), 'get_mail')
    body_html = fields.Function(fields.Binary('Body HTML',
        filename='body_html_filename'), 'get_mail')
    body_html_filename = fields.Function(fields.Char("Body HTML File Name"),
        'get_body_html_filename')
    body_plain = fields.Function(fields.Text('Body Plain'), 'get_mail')
    preview = fields.Function(fields.Text('Preview'), 'get_mail')
    deliveredto = fields.Char('Delivered-To')
    references = fields.Char('References')
    reply_to = fields.Char('Reply-To')
    num_attach = fields.Function(fields.Integer('Number of attachments'),
        'get_mail')
    attachments = fields.Function(fields.Text('Attachments'), 'get_mail')
    attachment_preview = fields.Function(fields.Binary('Attachments',
        filename='body_html_filename'), 'get_mail')
    message_id = fields.Char('Message-ID', help='Unique Message Identifier')
    in_reply_to = fields.Char('In-Reply-To')
    mail_file = fields.Binary('Mail File', file_id='mail_file_id',
        filename='mail_file_name')
    mail_file_id = fields.Char('Mail File ID')
    mail_file_name = fields.Function(fields.Char('Mail File Name'), 'get_mail')
    flag_send = fields.Boolean('Sent', states={'editable': False})
    flag_received = fields.Boolean('Received', readonly=True)
    flag_seen = fields.Boolean('Seen')
    flag_answered = fields.Boolean('Answered')
    flag_flagged = fields.Boolean('Flagged')
    flag_draft = fields.Boolean('Draft')
    flag_recent = fields.Boolean('Recent')
    size = fields.Integer('Size')
    resource = fields.Reference('Resource', selection='get_resource_models')
    parent = fields.Function(fields.Many2One('electronic.mail', 'Parent'),
            'get_parent')

    @classmethod
    def __setup__(cls):
        super().__setup__()
        cls._order.insert(0, ('date', 'DESC'))
        cls._buttons['open_attachments'] = {
            'invisible': ~Bool(Eval('num_attach')),
            }

    @classmethod
    @ModelView.button_action('electronic_mail.wizard_open_attachments')
    def open_attachments(cls, mails):
        pass

    @classmethod
    def __register__(cls, module_name):
        exists = backend.TableHandler.table_exist(cls._table)
        table_h = backend.TableHandler(cls, module_name)

        if (table_h.column_exist('reference')
                and not table_h.column_exist('references')):
            table_h.column_rename('reference', 'references')

        if exists:
            table_h.not_null_action('to', action='remove')
            table = cls.__table__()
            cursor = Transaction().connection.cursor()
            cursor.execute(*table.update(
                    columns=[table.from_],
                    values=['<empty>'],
                    where=table.from_ == Null))

        super(ElectronicMail, cls).__register__(module_name)

    def get_parent(self, name=None):
        ElectronicMail = Pool().get('electronic.mail')
        referenced_mails = None
        references = []
        if self.in_reply_to:
            referenced_mails = ElectronicMail.search([
                ('message_id', '=', self.in_reply_to)
                ], order=[('date', 'DESC'), ('id', 'DESC')], limit=1)
        if self.references:
            references = self.references.split()
        if not referenced_mails and references:
            referenced_mails = ElectronicMail.search([
                ('message_id', 'in', references)
                ], order=[('date', 'DESC'), ('id', 'DESC')], limit=1)
        if referenced_mails:
            return referenced_mails[0]

    @staticmethod
    def get_resource_models():
        pool = Pool()
        Model = pool.get('ir.model')
        ModelAccess = pool.get('ir.model.access')

        models = Model.get_name_items()
        if Transaction().check_access:
            access = ModelAccess.get_access([m for m, _ in models
                if not m.startswith('babi_execution_') or not m.startswith('www.')])
            models = [(m, n) for m, n in models if access.get(m) and access[m]['read']]
        return [(None, '')] + models

    def get_body_html_filename(self, name):
        return 'body-html-content.html'

    @property
    def all_to(self):
        mail = message_from_bytes(self.mail_file)
        parse_all_to = []
        if mail:
            all_to = getaddresses(mail.get_all('to', []))
            for to in all_to:
                parse_all_to.append((_decode_header(to[0]),
                        _decode_header(to[1])))
        return parse_all_to

    @property
    def all_cc(self):
        mail = message_from_bytes(self.mail_file)
        parse_all_cc = []
        if mail:
            all_cc = getaddresses(mail.get_all('cc', []))
            for cc in all_cc:
                parse_all_cc.append((_decode_header(cc[0]),
                        _decode_header(cc[1])))
        return parse_all_cc

    @property
    def all_bcc(self):
        mail = message_from_bytes(self.mail_file)
        parse_all_bcc = []
        if mail:
            all_bcc = getaddresses(mail.get_all('bcc', []))
            for bcc in all_bcc:
                parse_all_bcc.append(
                    (_decode_header(bcc[0]), _decode_header(bcc[1])))
        return parse_all_bcc

    @staticmethod
    def default_flag_seen():
        return False

    @staticmethod
    def default_flag_answered():
        return False

    @staticmethod
    def default_flag_flagged():
        return False

    @staticmethod
    def default_flag_recent():
        return False

    @classmethod
    def get_rec_name(cls, records, name):
        if not records:
            return {}
        res = {}
        for mail in records:
            # remove \r and \n characters on the subject because SAO
            # detect that "references" field is modified
            subject = mail.subject and mail.subject.replace( '\r', '') or ''
            subject = subject and subject.replace('\n', '')
            res[mail.id] = '%s (ID: %s)' % (subject, mail.id)
        return res

    def get_body(self, msg):
        """Returns the email body
        """
        maintype_text = {
            'body_plain': "",
            'body_html': ""
        }
        maintype_multipart = maintype_text.copy()
        if msg:
            if not msg.is_multipart():
                decode_body = _decode_body(msg)
                if msg.get_content_subtype() == "html":
                    maintype_text['body_html'] = decode_body
                else:
                    maintype_text['body_plain'] = decode_body
            else:
                for part in msg.walk():
                    maintype = part.get_content_maintype()
                    if maintype == 'text':
                        decode_body = _decode_body(part)
                        if part.get_content_subtype() == "html":
                            maintype_text['body_html'] = decode_body
                        else:
                            maintype_text['body_plain'] = decode_body
                    if (maintype_text['body_plain']
                            and maintype_text['body_html']):
                        break
                    if maintype == 'multipart':
                        for p in part.get_payload():
                            if p.get_content_maintype() == 'text':
                                decode_body = _decode_body(p)
                                if p.get_content_subtype() == 'html':
                                    maintype_multipart['body_html'] = (
                                        decode_body)
                                else:
                                    maintype_multipart['body_plain'] = (
                                        decode_body)
                    elif maintype != 'multipart' and not part.get_filename():
                        decode_body = _decode_body(part)
                        if not maintype_multipart['body_plain']:
                            maintype_multipart['body_plain'] = decode_body
                        if not maintype_multipart['body_html']:
                            maintype_multipart['body_html'] = decode_body
                if not maintype_text['body_plain']:
                    maintype_text['body_plain'] = (
                        maintype_multipart['body_plain'])
                if not maintype_text['body_html']:
                    maintype_text['body_html'] = (
                        maintype_multipart['body_html'])
        return maintype_text

    @staticmethod
    def _attachment_parts(msg):
        # Keep MIME order, including files with identical names.
        for part in msg.walk():
            if part.get_content_maintype() == 'multipart':
                continue
            filename = part.get_filename()
            if not filename and part.get_content_disposition() == 'attachment':
                ext = mimetypes.guess_extension(part.get_content_type())
                filename = 'attachment' + (ext or '.bin')
            if not filename:
                continue
            if filename.startswith('=?'):
                filename = _decode_header(filename)
            filename = re.split(r'[/\\]', filename)[-1]
            filename = re.sub(r'[\x00-\x1f\x7f]', '', filename).strip()
            if filename and filename not in {'.', '..'}:
                yield filename, part

    @classmethod
    def get_attachments(cls, msg):
        attachments = []
        if msg:
            for filename, part in cls._attachment_parts(msg):
                data = part.get_payload(decode=True)
                if data:
                    attachments.append({
                            'filename': filename,
                            'data': data,
                            'content_type': part.get_content_type(),
                            })
        return attachments

    @classmethod
    def get_mail(cls, mails, names):
        result = {}
        for fname in ['body', 'body_plain', 'body_html', 'num_attach',
                'mail_file_name', 'attachments', 'attachment_preview', 'preview']:
            result[fname] = {}
        with Transaction().set_context({'electronic.mail.mail_file': None}):
            # Ensure that mail_file returns a binary and not its size
            mails = cls.browse(mails)
        for mail in mails:
            if mail.mail_file:
                result['mail_file_name'][mail.id] = '%d.eml' % mail.id
                email = message_from_bytes(mail.mail_file, policy=EMAIL_DEFAULT_POLICY)
                body = mail.get_body(email)
                result['body_plain'][mail.id] = body.get('body_plain')
                body_html = utils.render_email(email)
                result['body'][mail.id] = body_html
                result['body_html'][mail.id] = utils.render_document(
                    body_html).encode('utf-8')
                filenames = [name for name, _ in cls._attachment_parts(email)]
                result['num_attach'][mail.id] = len(filenames)
                result['attachments'][mail.id] = '\n'.join(filenames)
                if 'attachment_preview' in names:
                    previews = [{'filename': name, 'data': part.get_payload(decode=True)
                            if name.lower().endswith(('.txt', '.csv', '.log', '.tsv'))
                            else b''} for name, part in cls._attachment_parts(email)]
                    result['attachment_preview'][mail.id] = utils.render_attachments(
                        previews)
                result['preview'][mail.id] = utils.render_document(body_html, email)
            else:
                result['mail_file_name'][mail.id] = None
                result['body'][mail.id] = None
                result['body_plain'][mail.id] = None
                result['body_html'][mail.id] = None
                result['num_attach'][mail.id] = None
                result['attachments'][mail.id] = None
                result['attachment_preview'][mail.id] = None
                result['preview'][mail.id] = None
        for fname in ['body_plain', 'body_html', 'num_attach', 'preview',
                'attachment_preview']:
            if fname not in names:
                del result[fname]
        return result

    @classmethod
    def create_from_mail(cls, mail, mailbox, record=None):
        """
        Creates a mail record from a given mail
        :param mail: email object
        :param mailbox: ID of the mailbox
        :param context: dict
        """

        mail_date = parse_mail_date(mail.get('date'))
        if mail_date is None:
            # Undated or malformed messages still need a usable activity date.
            mail_date = datetime.now(timezone.utc).replace(tzinfo=None)

        # email.message.replace_header may raise 'KeyError' if the header
        # 'content-transfer-encoding' is missing
        # FIXED at py3.8 https://bugs.python.org/issue27321
        try:
            mail_file = mail.as_bytes()
        except KeyError:
            return

        message_id = None
        if _decode_header(mail.get('message-id')):
            message_id = _decode_header(mail.get('message-id')).strip('\r\n\t')

        values = {
            'mailbox': mailbox,
            'from_': _decode_header(
                ",".join(mail.get('from', '').replace('\t', '').splitlines())),
            'sender': _decode_header(
                ",".join(mail.get('sender', '').replace(
                    '\t', '').splitlines())),
            'to': _decode_header(
                ",".join(mail.get('to', '').replace('\t', '').splitlines())),
            'cc': _decode_header(
                ",".join(mail.get('cc', '').replace('\t', '').splitlines())),
            'bcc': _decode_header(
                ",".join(mail.get('bcc', '').replace('\t', '').splitlines())),
            'subject': _decode_header(str(mail.get('subject'))).replace(
                '\n','').replace('\r', '').replace('\t', ''),
            'date': mail_date,
            'message_id': message_id,
            'in_reply_to': _decode_header(mail.get('in-reply-to', '')).strip(
                '\r\n\t'),
            'deliveredto': _decode_header(
                ",".join(mail.get('delivered-to', '').replace(
                    '\t', '').splitlines())),
            'references': _decode_header(
                ",".join(mail.get('references', '').replace(
                    '\t', '').splitlines())),
            'reply_to': _decode_header(
                ",".join(mail.get('reply-to', '').replace(
                    '\t', '').splitlines())),
            'mail_file': mail_file,
            'size': getsizeof(mail.__bytes__()),
            'resource': ('%s,%s' % (record.__name__, record.id)
                if record else None),
            }

        mail = cls.create([values])[0]
        return mail

    @staticmethod
    def validate_emails(email, raise_exception=True):
        '''Validate if emails ara corect formated.
        :param emails: list strings
        Return only the correct mails.
        '''
        as_list = isinstance(email, (list, set))
        if isinstance(email, list):
            emails = email
        elif isinstance(email, set):
            emails = list(email)
        elif isinstance(email, str):
            emails = [email]
        else:
            if raise_exception:
                raise UserError(
                    gettext('electronic_mail.not_validate_emails', email=email))
            else:
                return

        correct_mails = []
        for em in emails:
            segments = [s.strip() for s in re.split(r'[;,]+', em) if s.strip()]
            addresses = []
            for segment in segments:
                if any(c in segment for c in '<>"'):
                    addresses.extend(getaddresses([segment]))
                else:
                    # Backward compatibility for whitespace-separated addresses.
                    addresses.extend(
                        ('', e.strip()) for e in re.split(r'\s+', segment)
                        if e.strip())
            for name, address in addresses:
                if not address:
                    continue
                try:
                    if validate_email(address):
                        if name:
                            correct_mails.append(formataddr((name, address)))
                        else:
                            correct_mails.append(address)
                except EmailNotValidError:
                    continue

        if as_list:
            return correct_mails
        else:
            return ", ".join(correct_mails)


class OpenAttachmentsStart(ModelView):
    "Open Attachments"
    __name__ = 'electronic.mail.open_attachments.start'

    mail = fields.Many2One('electronic.mail', 'Email', readonly=True)
    attachment = fields.Selection('get_files', 'Attachment', sort=False,
        translate=False, required=True)
    filename = fields.Char('Filename', readonly=True)
    document = fields.Binary('File', filename='filename', readonly=True,
        states={'invisible': ~Bool(Eval('document'))})
    download = fields.Binary('File', filename='filename', readonly=True,
        states={'invisible': ~Bool(Eval('download'))})

    def _parts(self):
        if not self.mail:
            return []
        Mail = Pool().get('electronic.mail')
        with Transaction().set_context({'electronic.mail.mail_file': None}):
            values, = Mail.read([self.mail.id], ['mail_file'])
        if not values['mail_file']:
            return []
        msg = message_from_bytes(
            values['mail_file'], policy=EMAIL_DEFAULT_POLICY)
        return list(Mail._attachment_parts(msg))

    @fields.depends('mail')
    def get_files(self):
        return [(str(i), '%d. %s' % (i + 1, name))
            for i, (name, _) in enumerate(self._parts())]

    @fields.depends('mail', 'attachment')
    def on_change_attachment(self):
        self.document = self.download = self.filename = None
        for i, (name, part) in enumerate(self._parts()):
            if str(i) != self.attachment:
                continue
            self.filename = name
            data = part.get_payload(decode=True)
            if (part.get_content_type() == 'message/rfc822'
                    and part.is_multipart()):
                data = part.get_payload(0).as_bytes()
            if name.lower().endswith(('.pdf', '.jpg', '.jpeg', '.png',
                        '.gif', '.webp', '.txt')):
                self.document = data
            else:
                self.download = data
            break


class OpenAttachments(Wizard):
    "Open Attachments"
    __name__ = 'electronic.mail.open_attachments'
    _readonly = True

    start = StateView('electronic.mail.open_attachments.start',
        'electronic_mail.open_attachments_start_form', [
            Button('Close', 'end', 'tryton-close', default=True),
            ])

    def default_start(self, fields):
        return {'mail': self.record.id, 'attachment': '0'}
