from __future__ import annotations

from ezmail import EzReader, EzMail  # type: ignore
from subprocess import run, STARTUPINFO, STARTF_USESHOWWINDOW, CREATE_NO_WINDOW
from typing import Any
import threading, sys, os, webbrowser, json, logging, imaplib, ssl, winreg, hashlib, secrets
from logging.handlers import RotatingFileHandler
from datetime import datetime as _dt, timedelta as _timedelta
import email as _email_mod
import email.policy
from email.header import decode_header as _hdr_decode
from pystray import Icon, MenuItem, Menu # type: ignore
from PIL import Image
from re import findall, compile as _re_compile
from flask import Flask, request, jsonify, render_template_string, send_file

# ── Paths ──────────────────────────────────────────────────────────────────────
CONFIG_DIR  = os.path.join(os.environ.get('PROGRAMDATA', r'C:\ProgramData'), 'EmailManager')
CONFIG_PATH = os.path.join(CONFIG_DIR, 'data.json')
LOG_PATH    = os.path.join(CONFIG_DIR, 'emailmanager.log')

IS_FROZEN = bool(getattr(sys, 'frozen', False))
BASE_DIR  = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))

ICON_ACTIVE  = os.path.join(BASE_DIR, 'active.ico')
ICON_STOPPED = os.path.join(BASE_DIR, 'stopped.ico')

FLASK_PORT = 5050

# ── Version ────────────────────────────────────────────────────────────────────
# Keep in sync with installer.iss's MyAppVersion when cutting a release.
APP_VERSION       = '1.8.0'
RELEASES_URL      = 'https://github.com/LuizBrunca/EmailManager/releases/latest'

# ── Logger ─────────────────────────────────────────────────────────────────────
os.makedirs(CONFIG_DIR, exist_ok=True)
_logger = logging.getLogger('emailmanager')
_logger.setLevel(logging.DEBUG)
_fh = RotatingFileHandler(LOG_PATH, maxBytes=1_000_000, backupCount=3, encoding='utf-8')
_fh.setFormatter(logging.Formatter('%(asctime)s [%(levelname)s] %(message)s', datefmt='%Y-%m-%d %H:%M:%S'))
_logger.addHandler(_fh)

# ── Global state ───────────────────────────────────────────────────────────────
stop_event = threading.Event()
bg_thread: threading.Thread | None = None
tray_icon: Icon | None = None  # type: ignore
_notifications_enabled: bool = True
_state_lock = threading.Lock()
_runtime_state: dict[str, Any] = {
    'cycle': 0,
    'last_cycle_at': None,
    'started_at': None,
    'accounts': {},
}

def _update_runtime_state(**changes: Any) -> None:
    with _state_lock:
        _runtime_state.update(changes)

def _update_account_state(name: str, **changes: Any) -> None:
    with _state_lock:
        current = dict(_runtime_state['accounts'].get(name, {}))
        current.update(changes)
        _runtime_state['accounts'][name] = current

def _runtime_snapshot() -> dict[str, Any]:
    with _state_lock:
        snapshot = dict(_runtime_state)
        snapshot['accounts'] = [
            {'name': name, **state}
            for name, state in _runtime_state['accounts'].items()
        ]
    snapshot['monitoring'] = bool(bg_thread and bg_thread.is_alive() and not stop_event.is_set())
    snapshot['notifications_enabled'] = _notifications_enabled
    return snapshot

# ── Language (i18n) ────────────────────────────────────────────────────────────
# The language lives in HKCU\Software\EmailManager\Language. The installer writes
# its own language name there ("english" / "brazilianportuguese"); the Settings
# page writes "en" / "pt-BR". With no value, the Windows display language decides.
# The log stays in English on purpose (easier to debug and to search for errors).
_APP_REG_PATH       = r'Software\EmailManager'
_LANG_VALUE_NAME    = 'Language'
DEFAULT_LANGUAGE    = 'en'
_LANGUAGE_ALIASES   = {
    'en': 'en', 'english': 'en', 'en-us': 'en',
    'pt-br': 'pt-BR', 'pt': 'pt-BR', 'brazilianportuguese': 'pt-BR',
}
# Locale handed to the browser for date formatting.
_JS_LOCALES = {'en': 'en-US', 'pt-BR': 'pt-BR'}

STRINGS: dict[str, dict[str, str]] = {
    'en': {
        # Validation / API errors
        'err.interval_min':        'Check interval must be at least 10 seconds.',
        'err.interval_nan':        'Check interval must be a number.',
        'err.accounts_list':       'Accounts must be a list.',
        'err.account_invalid':     'Account {index} is invalid.',
        'err.name_required':       'Account {index}: name is required.',
        'err.duplicate_name':      'Duplicate account name: {name}.',
        'err.email_invalid':       '{label}: enter a valid email address.',
        'err.password_required':   '{label}: password or app password is required.',
        'err.server_required':     '{label}: IMAP server is required.',
        'err.port_range':          '{label}: IMAP port must be between 1 and 65535.',
        'err.filter_required':     'Set at least one filter.',
        'err.dates_invalid':       'Enter valid cleanup dates.',
        'err.date_order':          'The start date cannot be after the end date.',
        'err.preview_unreadable':  'Server returned {count} matching email(s) but none could be read (see log for the raw IMAP response).',
        'err.toast_expired':       'This notification has expired. It will be shown again on the next check.',
        'err.account_not_found_named': 'Account not found: {account}',
        'err.account_not_found':   'Account not found.',
        'err.mark_read_failed':    'Could not mark the email as read on {account}.',
        'err.mark_read_exc':       'Could not mark the email as read: {error}',
        'err.invalid_json':        'Invalid JSON',
        'err.invalid_action':      'Invalid action.',
        'err.invalid_account_data': 'Invalid account data.',
        'err.invalid_language':    'Invalid language.',
        'err.inbox_unavailable':   'Connected, but INBOX could not be opened.',
        'err.folder_not_found':    'Folder not found: {folder}',
        'err.mailbox_changed':     'Mailbox contents changed since the preview. Run Preview again before deleting.',
        'acct.fallback_label':     'Account {index}',
        'mail.no_subject':         '(no subject)',

        # Notifications
        'toast.new_email':         'New email — {name}',
        'toast.email_summary':     'From: {sender}\nSubject: {subject}',
        'toast.email_body':        '\nBody: {body}',
        'toast.open_email':        'Open email',
        'toast.mark_read':         'Mark as read',
        'toast.read_error':        'Error reading {name}: {error}',
        'toast.config_error':      'Could not load config: {error}',
        'toast.no_accounts':       'No accounts configured.\nOpen Settings to add one.',
        'toast.started':           'Monitoring started.\nLog: {path}',
        'toast.stopped':           'Monitoring stopped.',
        'toast.log_missing':       'Log file not found:\n{path}',
        'toast.exiting':           'Exiting...',
        'toast.not_running':       'EmailManager is not running, so the email was not marked as read.',

        # Tray menu
        'tray.notifications_on':   'Notifications: On',
        'tray.notifications_off':  'Notifications: Off',
        'tray.view_log':           'View Log',
        'tray.exit':               'Exit',

        # Shared UI
        'nav.settings':            'Settings',
        'nav.cleanup':             'Cleanup',
        'action.start':            'Start',
        'action.stop':             'Stop',
        'action.restart':          'Restart',
        'ui.loading':              'Loading…',
        'ui.error':                'Error',
        'ui.unknown_error':        'Unknown error',
        'ui.unreachable':          'Could not reach the app.',

        # Settings page
        's.eyebrow':               'Local inbox control',
        's.headline':              'Your mail, quietly under control.',
        's.intro':                 'Monitor every configured inbox, tune notifications, and catch connection issues before they become missed messages.',
        's.notifications':         'Notifications',
        's.status_aria':           'Monitoring status',
        's.monitoring':            'Monitoring',
        's.accounts':              'Accounts',
        's.last_check':            'Last check',
        's.n_configured':          '{n} configured',
        's.not_yet':               'Not yet',
        's.general':               'General',
        's.interval':              'Check interval (seconds)',
        's.interval_hint':         'Minimum: 10 seconds',
        's.max_age':               'Only notify unread mail received in the last (days)',
        's.max_age_hint':          'Prevents a flood of notifications for old unread mail. 0 = no limit.',
        's.language':              'Language',
        's.language_hint':         'The page reloads in the new language after saving.',
        's.start_with_windows':    'Start EmailManager automatically when Windows starts',
        's.email_accounts':        'Email Accounts',
        's.add_account':           'Add Account',
        's.no_accounts':           'No accounts configured. Click "Add Account" to get started.',
        's.save':                  'Save & Apply',
        's.unsaved':               'Unsaved changes',
        's.save_restarts':         'Saving restarts monitoring.',
        's.check_updates':         'Check for updates',
        's.no_recent_check':       'No recent check',
        's.new_account':           'New Account',
        's.account_name':          'Account name',
        's.account_name_ph':       'e.g. Work Gmail',
        's.notify_account':        'Enable notifications for this account',
        's.notify_non_important':  'Notify non-important emails',
        's.url':                   'URL to open on notification',
        's.url_hint':              'Opened when clicking a toast notification.',
        's.email':                 'Email address',
        's.email_ph':              'you@example.com',
        's.password':              'Password / App Password',
        's.show_password':         'Show password',
        's.hide_password':         'Hide password',
        's.imap_server':           'IMAP server',
        's.imap_port':             'IMAP port',
        's.verify_ssl':            'Verify SSL certificate (uncheck only for a trusted internal server with a self-signed certificate)',
        's.blacklist':             'Blacklist',
        's.blacklist_hint':        'One sender per line. Matching emails are moved to trash.',
        's.whitelist':             'Whitelist',
        's.whitelist_hint':        'One sender per line. If set, only these senders trigger notifications.',
        's.importants':            'Importants',
        's.importants_hint':       'One sender per line. These always trigger notifications and the email is <strong>left unread</strong> until you read it manually.',
        's.test_connection':       'Test connection',
        's.remove':                'Remove',
        's.this_account':          'this account',
        's.confirm_remove':        'Remove {name} from EmailManager?',
        's.load_failed':           'Could not load settings.',
        's.names_unique':          'Account names must be unique.',
        's.testing':               'Testing…',
        's.connecting':            'Connecting securely to the IMAP server…',
        's.connection_failed':     'Connection failed.',
        's.connected':             '✓ Connected · {n} folder(s) found',
        's.active':                'Active',
        's.stopped':               'Stopped',
        's.enabled':               'Enabled',
        's.muted':                 'Muted',
        's.mute_notifications':    'Mute notifications',
        's.enable_notifications':  'Enable notifications',
        's.status_ok':             'Healthy',
        's.status_error':          'Error',
        's.status_checking':       'Checking',
        's.unavailable':           'Unavailable',
        's.updating_notifications': 'Updating notifications…',
        's.updating_monitoring':   'Updating monitoring…',
        's.action_failed':         'Action failed.',
        's.updated':               '✓ Updated.',
        's.saving':                'Saving settings…',
        's.saved':                 '✓ Saved — monitoring restarted.',

        # Cleanup page
        'c.eyebrow':               'Mailbox cleanup',
        'c.headline':              'Find the noise. Remove it safely.',
        'c.intro':                 'Search a real IMAP folder, review the exact matches, and only then permanently remove the selected batch.',
        'c.target':                'Target',
        'c.account':               'Account',
        'c.select_account':        '— select account —',
        'c.folder':                'Folder',
        'c.folder_hint':           'Select an account to load its real folder list.',
        'c.filters':               'Filters',
        'c.filters_note':          '— at least one required, combined with AND',
        'c.sender':                'Sender (partial or full)',
        'c.sender_ph':             'e.g.  spam@example.com  or  @newsletter.com  or  marketing',
        'c.date_from':             'Received from',
        'c.date_to':               'Received up to',
        'c.results':               'Results',
        'c.warning':               '⚠ Deletion is permanent and cannot be undone.',
        'c.col_from':              'From',
        'c.col_subject':           'Subject',
        'c.col_date':              'Date',
        'c.preview':               'Preview',
        'c.delete_pre':            'Delete',
        'c.delete_post':           'emails permanently',
        'c.loading_folders':       'Loading folders…',
        'c.folders_found':         '{n} folder(s) found.',
        'c.folders_failed':        'Could not load folders.',
        'c.filters_changed':       'Filters changed — run Preview again.',
        'c.select_account_first':  'Select an account first.',
        'c.searching':             'Searching…',
        'c.showing_first':         '(showing first 200 of {total})',
        'c.confirm_delete':        'Permanently delete {n} email(s)?\n\nThis cannot be undone.',
        'c.deleting':              'Deleting…',
        'c.deleted':               '✓ {n} email(s) deleted.',
    },
    'pt-BR': {
        # Validation / API errors
        'err.interval_min':        'O intervalo de verificação deve ser de pelo menos 10 segundos.',
        'err.interval_nan':        'O intervalo de verificação deve ser um número.',
        'err.accounts_list':       'As contas devem ser uma lista.',
        'err.account_invalid':     'A conta {index} é inválida.',
        'err.name_required':       'Conta {index}: o nome é obrigatório.',
        'err.duplicate_name':      'Nome de conta repetido: {name}.',
        'err.email_invalid':       '{label}: informe um endereço de e-mail válido.',
        'err.password_required':   '{label}: a senha ou senha de app é obrigatória.',
        'err.server_required':     '{label}: o servidor IMAP é obrigatório.',
        'err.port_range':          '{label}: a porta IMAP deve estar entre 1 e 65535.',
        'err.filter_required':     'Defina pelo menos um filtro.',
        'err.dates_invalid':       'Informe datas válidas para a limpeza.',
        'err.date_order':          'A data inicial não pode ser posterior à data final.',
        'err.preview_unreadable':  'O servidor encontrou {count} e-mail(s), mas nenhum pôde ser lido (veja no log a resposta IMAP original).',
        'err.toast_expired':       'Esta notificação expirou. Ela vai aparecer de novo na próxima verificação.',
        'err.account_not_found_named': 'Conta não encontrada: {account}',
        'err.account_not_found':   'Conta não encontrada.',
        'err.mark_read_failed':    'Não foi possível marcar o e-mail como lido em {account}.',
        'err.mark_read_exc':       'Não foi possível marcar o e-mail como lido: {error}',
        'err.invalid_json':        'JSON inválido',
        'err.invalid_action':      'Ação inválida.',
        'err.invalid_account_data': 'Dados da conta inválidos.',
        'err.invalid_language':    'Idioma inválido.',
        'err.inbox_unavailable':   'Conectado, mas não foi possível abrir a caixa de entrada (INBOX).',
        'err.folder_not_found':    'Pasta não encontrada: {folder}',
        'err.mailbox_changed':     'A caixa de e-mail mudou desde a pré-visualização. Clique em Pré-visualizar de novo antes de excluir.',
        'acct.fallback_label':     'Conta {index}',
        'mail.no_subject':         '(sem assunto)',

        # Notifications
        'toast.new_email':         'Novo e-mail — {name}',
        'toast.email_summary':     'De: {sender}\nAssunto: {subject}',
        'toast.email_body':        '\nCorpo: {body}',
        'toast.open_email':        'Abrir e-mail',
        'toast.mark_read':         'Marcar como lido',
        'toast.read_error':        'Erro ao ler {name}: {error}',
        'toast.config_error':      'Não foi possível carregar a configuração: {error}',
        'toast.no_accounts':       'Nenhuma conta configurada.\nAbra as Configurações para adicionar uma.',
        'toast.started':           'Monitoramento iniciado.\nLog: {path}',
        'toast.stopped':           'Monitoramento parado.',
        'toast.log_missing':       'Arquivo de log não encontrado:\n{path}',
        'toast.exiting':           'Saindo...',
        'toast.not_running':       'O EmailManager não está em execução, então o e-mail não foi marcado como lido.',

        # Tray menu
        'tray.notifications_on':   'Notificações: Ativadas',
        'tray.notifications_off':  'Notificações: Desativadas',
        'tray.view_log':           'Ver log',
        'tray.exit':               'Sair',

        # Shared UI
        'nav.settings':            'Configurações',
        'nav.cleanup':             'Limpeza',
        'action.start':            'Iniciar',
        'action.stop':             'Parar',
        'action.restart':          'Reiniciar',
        'ui.loading':              'Carregando…',
        'ui.error':                'Erro',
        'ui.unknown_error':        'Erro desconhecido',
        'ui.unreachable':          'Não foi possível se comunicar com o app.',

        # Settings page
        's.eyebrow':               'Controle local da caixa de entrada',
        's.headline':              'Seus e-mails sob controle, sem barulho.',
        's.intro':                 'Monitore todas as caixas configuradas, ajuste as notificações e identifique problemas de conexão antes que virem mensagens perdidas.',
        's.notifications':         'Notificações',
        's.status_aria':           'Status do monitoramento',
        's.monitoring':            'Monitoramento',
        's.accounts':              'Contas',
        's.last_check':            'Última verificação',
        's.n_configured':          '{n} configurada(s)',
        's.not_yet':               'Ainda não',
        's.general':               'Geral',
        's.interval':              'Intervalo de verificação (segundos)',
        's.interval_hint':         'Mínimo: 10 segundos',
        's.max_age':               'Só notificar e-mails não lidos recebidos nos últimos (dias)',
        's.max_age_hint':          'Evita uma enxurrada de notificações de e-mails antigos não lidos. 0 = sem limite.',
        's.language':              'Idioma',
        's.language_hint':         'A página é recarregada no novo idioma ao salvar.',
        's.start_with_windows':    'Iniciar o EmailManager automaticamente com o Windows',
        's.email_accounts':        'Contas de e-mail',
        's.add_account':           'Adicionar conta',
        's.no_accounts':           'Nenhuma conta configurada. Clique em "Adicionar conta" para começar.',
        's.save':                  'Salvar e aplicar',
        's.unsaved':               'Alterações não salvas',
        's.save_restarts':         'Salvar reinicia o monitoramento.',
        's.check_updates':         'Verificar atualizações',
        's.no_recent_check':       'Nenhuma verificação recente',
        's.new_account':           'Nova conta',
        's.account_name':          'Nome da conta',
        's.account_name_ph':       'ex.: Gmail do trabalho',
        's.notify_account':        'Ativar notificações para esta conta',
        's.notify_non_important':  'Notificar e-mails não importantes',
        's.url':                   'URL aberta pela notificação',
        's.url_hint':              'Aberta ao clicar na notificação.',
        's.email':                 'Endereço de e-mail',
        's.email_ph':              'voce@exemplo.com',
        's.password':              'Senha / Senha de app',
        's.show_password':         'Mostrar senha',
        's.hide_password':         'Ocultar senha',
        's.imap_server':           'Servidor IMAP',
        's.imap_port':             'Porta IMAP',
        's.verify_ssl':            'Verificar o certificado SSL (desmarque só para um servidor interno confiável com certificado autoassinado)',
        's.blacklist':             'Lista de bloqueio',
        's.blacklist_hint':        'Um remetente por linha. Os e-mails desses remetentes vão para a lixeira.',
        's.whitelist':             'Lista de permissão',
        's.whitelist_hint':        'Um remetente por linha. Se preenchida, só esses remetentes geram notificações.',
        's.importants':            'Importantes',
        's.importants_hint':       'Um remetente por linha. Esses sempre geram notificação e o e-mail <strong>continua não lido</strong> até você abri-lo.',
        's.test_connection':       'Testar conexão',
        's.remove':                'Remover',
        's.this_account':          'esta conta',
        's.confirm_remove':        'Remover {name} do EmailManager?',
        's.load_failed':           'Não foi possível carregar as configurações.',
        's.names_unique':          'Os nomes das contas devem ser diferentes entre si.',
        's.testing':               'Testando…',
        's.connecting':            'Conectando com segurança ao servidor IMAP…',
        's.connection_failed':     'Falha na conexão.',
        's.connected':             '✓ Conectado · {n} pasta(s) encontrada(s)',
        's.active':                'Ativo',
        's.stopped':               'Parado',
        's.enabled':               'Ativadas',
        's.muted':                 'Silenciadas',
        's.mute_notifications':    'Silenciar notificações',
        's.enable_notifications':  'Ativar notificações',
        's.status_ok':             'Funcionando',
        's.status_error':          'Erro',
        's.status_checking':       'Verificando',
        's.unavailable':           'Indisponível',
        's.updating_notifications': 'Atualizando notificações…',
        's.updating_monitoring':   'Atualizando monitoramento…',
        's.action_failed':         'A ação falhou.',
        's.updated':               '✓ Atualizado.',
        's.saving':                'Salvando configurações…',
        's.saved':                 '✓ Salvo — monitoramento reiniciado.',

        # Cleanup page
        'c.eyebrow':               'Limpeza da caixa de e-mail',
        'c.headline':              'Encontre o lixo. Remova com segurança.',
        'c.intro':                 'Pesquise uma pasta IMAP real, revise exatamente o que foi encontrado e só então exclua o lote de forma definitiva.',
        'c.target':                'Onde procurar',
        'c.account':               'Conta',
        'c.select_account':        '— selecione a conta —',
        'c.folder':                'Pasta',
        'c.folder_hint':           'Selecione uma conta para carregar as pastas dela.',
        'c.filters':               'Filtros',
        'c.filters_note':          '— pelo menos um é obrigatório; todos precisam ser atendidos',
        'c.sender':                'Remetente (parcial ou completo)',
        'c.sender_ph':             'ex.:  spam@exemplo.com  ou  @newsletter.com  ou  marketing',
        'c.date_from':             'Recebidos a partir de',
        'c.date_to':               'Recebidos até',
        'c.results':               'Resultados',
        'c.warning':               '⚠ A exclusão é definitiva e não pode ser desfeita.',
        'c.col_from':              'De',
        'c.col_subject':           'Assunto',
        'c.col_date':              'Data',
        'c.preview':               'Pré-visualizar',
        'c.delete_pre':            'Excluir',
        'c.delete_post':           'e-mails definitivamente',
        'c.loading_folders':       'Carregando pastas…',
        'c.folders_found':         '{n} pasta(s) encontrada(s).',
        'c.folders_failed':        'Não foi possível carregar as pastas.',
        'c.filters_changed':       'Os filtros mudaram — clique em Pré-visualizar de novo.',
        'c.select_account_first':  'Selecione uma conta primeiro.',
        'c.searching':             'Pesquisando…',
        'c.showing_first':         '(mostrando os primeiros 200 de {total})',
        'c.confirm_delete':        'Excluir definitivamente {n} e-mail(s)?\n\nIsso não pode ser desfeito.',
        'c.deleting':              'Excluindo…',
        'c.deleted':               '✓ {n} e-mail(s) excluído(s).',
    },
}

def _normalize_language(value: Any) -> str | None:
    return _LANGUAGE_ALIASES.get(str(value or '').strip().lower())

def _windows_ui_language() -> str:
    try:
        import ctypes
        langid = ctypes.windll.kernel32.GetUserDefaultUILanguage()
        return 'pt-BR' if (langid & 0x3FF) == 0x16 else DEFAULT_LANGUAGE  # 0x16 = LANG_PORTUGUESE
    except Exception:
        return DEFAULT_LANGUAGE

def read_language_setting() -> str:
    """Registry value (installer or Settings page) → Windows display language → English."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _APP_REG_PATH) as key:
            value, _ = winreg.QueryValueEx(key, _LANG_VALUE_NAME)
        language = _normalize_language(value)
        if language:
            return language
    except OSError:
        pass
    return _windows_ui_language()

def save_language_setting(language: str) -> None:
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _APP_REG_PATH) as key:
        winreg.SetValueEx(key, _LANG_VALUE_NAME, 0, winreg.REG_SZ, language)

_language: str = read_language_setting()

def set_language(language: str) -> None:
    global _language
    _language = language
    if tray_icon:
        tray_icon.update_menu()

def t(key: str, **values: Any) -> str:
    """Translated text for key, falling back to English, then to the key itself."""
    text = STRINGS[_language].get(key) or STRINGS[DEFAULT_LANGUAGE].get(key, key)
    return text.format(**values) if values else text

# ── Flask app ──────────────────────────────────────────────────────────────────
logging.getLogger('werkzeug').setLevel(logging.ERROR)
web_app = Flask(__name__)

# ── Config ─────────────────────────────────────────────────────────────────────
_DEFAULT_CONFIG: dict[str, Any] = {
    'interval': 30,
    'notifications_enabled': True,
    'start_with_windows': False,
    'notify_max_age_days': 5,
    'accounts': [],
}

def ensure_config_dir() -> None:
    os.makedirs(CONFIG_DIR, exist_ok=True)

def read_config() -> dict[str, Any]:
    ensure_config_dir()
    if not os.path.exists(CONFIG_PATH):
        _logger.warning('Config not found — creating default at %s', CONFIG_PATH)
        write_config(_DEFAULT_CONFIG)
        return dict(_DEFAULT_CONFIG)
    with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
        data: Any = json.load(f)
    if isinstance(data, list):
        return {'interval': 30, 'notifications_enabled': True, 'accounts': data}
    return data

def write_config(config: dict[str, Any]) -> None:
    ensure_config_dir()
    with open(CONFIG_PATH, 'w', encoding='utf-8') as f:
        json.dump(config, f, indent=2, ensure_ascii=False)

def _validate_config(data: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    try:
        interval = int(data.get('interval', 30))
        if interval < 10:
            errors.append(t('err.interval_min'))
    except (TypeError, ValueError):
        errors.append(t('err.interval_nan'))

    if 'language' in data and not _normalize_language(data.get('language')):
        errors.append(t('err.invalid_language'))

    accounts = data.get('accounts', [])
    if not isinstance(accounts, list):
        return errors + [t('err.accounts_list')]

    seen_names: set[str] = set()
    for index, account in enumerate(accounts, start=1):
        if not isinstance(account, dict):
            errors.append(t('err.account_invalid', index=index))
            continue
        account_auth = account.get('account') if isinstance(account.get('account'), dict) else {}
        account_imap = account.get('imap') if isinstance(account.get('imap'), dict) else {}
        name = str(account.get('nome', '')).strip()
        email_address = str(account_auth.get('email', '')).strip()
        password = str(account_auth.get('auth_value', ''))
        server = str(account_imap.get('server', '')).strip()
        try:
            port = int(account_imap.get('port', 0))
        except (TypeError, ValueError):
            port = 0

        label = name or t('acct.fallback_label', index=index)
        if not name:
            errors.append(t('err.name_required', index=index))
        elif name.casefold() in seen_names:
            errors.append(t('err.duplicate_name', name=name))
        else:
            seen_names.add(name.casefold())
        if not email_address or '@' not in email_address:
            errors.append(t('err.email_invalid', label=label))
        if not password:
            errors.append(t('err.password_required', label=label))
        if not server:
            errors.append(t('err.server_required', label=label))
        if not 1 <= port <= 65535:
            errors.append(t('err.port_range', label=label))
    return errors

# ── Start with Windows ────────────────────────────────────────────────────────
_RUN_KEY_PATH   = r'Software\Microsoft\Windows\CurrentVersion\Run'
_RUN_VALUE_NAME = 'EmailManager'

def set_start_with_windows(enabled: bool) -> None:
    """Add/remove the per-user autostart entry (HKCU\\...\\Run) for this app."""
    try:
        key = winreg.CreateKey(winreg.HKEY_CURRENT_USER, _RUN_KEY_PATH)
    except OSError as exc:
        _logger.exception('Could not open Run registry key: %s', exc)
        return
    try:
        if enabled:
            exe_path = sys.executable if IS_FROZEN else os.path.abspath(__file__)
            winreg.SetValueEx(key, _RUN_VALUE_NAME, 0, winreg.REG_SZ, f'"{exe_path}"')
            _logger.info('Start-with-Windows enabled (%s)', exe_path)
        else:
            try:
                winreg.DeleteValue(key, _RUN_VALUE_NAME)
            except FileNotFoundError:
                pass
            _logger.info('Start-with-Windows disabled')
    finally:
        winreg.CloseKey(key)

def build_readers(config: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    accounts = config.get('accounts', [])
    interval = int(config.get('interval', 30))
    _logger.info('Config loaded — interval: %ds, accounts: %d', interval, len(accounts))
    readers = []
    for d in accounts:
        _logger.info('  Account: %s (%s)', d['nome'], d['account'].get('email', '?'))
        readers.append({
            'name': d['nome'],
            'reader': EzReader(d['imap'], d['account']),
            'url': d.get('url', ''),
            'black_list': d.get('black_list', []),
            'white_list': d.get('white_list', []),
            'important_list': d.get('important_list', []),
            'notify': d.get('notify', True),
            'notify_non_important': d.get('notify_non_important', True),
        })
    return readers, interval

# ── IMAP cleanup helpers ───────────────────────────────────────────────────────
def _imap_connect(acct_cfg: dict) -> imaplib.IMAP4_SSL:
    imap = acct_cfg['imap']
    acc  = acct_cfg['account']
    ctx  = ssl.create_default_context()
    if not imap.get('verify_ssl', True):
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    conn = imaplib.IMAP4_SSL(imap['server'], int(imap['port']), ssl_context=ctx, timeout=15)
    conn.login(acc['email'], acc['auth_value'])
    return conn

def _decode_hdr(raw: Any) -> str:
    if raw is None:
        return ''
    # msg.get(...) can hand back str, bytes, or (for headers containing raw
    # non-ASCII bytes without proper RFC2047 encoding) an email.header.Header
    # instance — str() on any of those yields the right text to feed decode_header.
    text = raw.decode('utf-8', 'replace') if isinstance(raw, bytes) else str(raw)
    parts = _hdr_decode(text)
    out = ''
    for part, enc in parts:
        out += part.decode(enc or 'utf-8', 'replace') if isinstance(part, bytes) else str(part)
    return out.strip()

def _imap_date(iso: str) -> str:
    return _dt.strptime(iso, '%Y-%m-%d').strftime('%d-%b-%Y')

def _build_criteria(sender: str, date_from: str, date_to: str) -> str:
    parts = []
    if sender:
        parts.append(f'FROM "{sender.replace(chr(34), "")}"')
    if date_from:
        parts.append(f'SINCE {_imap_date(date_from)}')
    if date_to:
        # IMAP BEFORE is exclusive; add one day so the date selected in the UI
        # is included in the cleanup range.
        inclusive_end = (_dt.strptime(date_to, '%Y-%m-%d') + _timedelta(days=1)).strftime('%Y-%m-%d')
        parts.append(f'BEFORE {_imap_date(inclusive_end)}')
    return '(' + (' '.join(parts) if parts else 'ALL') + ')'

def _cleanup_filter_error(sender: str, date_from: str, date_to: str) -> str | None:
    if not sender and not date_from and not date_to:
        return t('err.filter_required')
    try:
        start = _dt.strptime(date_from, '%Y-%m-%d') if date_from else None
        end = _dt.strptime(date_to, '%Y-%m-%d') if date_to else None
    except ValueError:
        return t('err.dates_invalid')
    if start and end and start > end:
        return t('err.date_order')
    return None

_UID_RE = _re_compile(r'UID (\d+)')

def _fetch_preview(conn: imaplib.IMAP4_SSL, uids: list[bytes], limit: int = 200) -> list[dict]:
    """Fetch headers for the given UIDs in a single batched IMAP command.

    Fetching one UID per round-trip made this take minutes on mailboxes with
    a large backlog (and silently dropped rows whenever a single round-trip
    failed). A single FETCH covering the whole UID set is both far faster
    and doesn't discard everything if the server hiccups on one message."""
    subset = uids[:limit]
    if not subset:
        return []

    status, raw = conn.uid('fetch', b','.join(subset), '(UID BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])')
    _logger.debug('Cleanup preview: fetch status=%s, %d raw response item(s): %r', status, len(raw or []), raw)
    if status != 'OK':
        raise RuntimeError(f'IMAP FETCH failed (status={status}): {raw!r}')

    preview = []
    for item in raw:
        if not isinstance(item, tuple) or len(item) < 2:
            continue
        info = item[0].decode('utf-8', 'replace') if isinstance(item[0], bytes) else str(item[0])
        m = _UID_RE.search(info)
        if not m:
            _logger.warning('Cleanup preview: could not find UID in FETCH response line: %r', info)
            continue
        try:
            msg = _email_mod.message_from_bytes(item[1], policy=email.policy.default)
            preview.append({
                'uid':     m.group(1),
                'from':    _decode_hdr(msg.get('From', '')),
                'subject': _decode_hdr(msg.get('Subject', t('mail.no_subject'))),
                'date':    msg.get('Date', ''),
            })
        except Exception:
            _logger.warning('Cleanup preview: could not parse one message header', exc_info=True)

    if not preview:
        _logger.warning('Cleanup preview: %d UID(s) requested but 0 parsed — raw response: %r', len(subset), raw)
        raise RuntimeError(t('err.preview_unreadable', count=len(subset)))
    return preview

def _imap_folder(folder: str) -> str:
    """Quote folder names that contain spaces or start with '[' as required by IMAP."""
    if ' ' in folder or folder.startswith('['):
        return f'"{folder}"'
    return folder

_LIST_RE = _re_compile(r'^\(([^)]*)\)\s+"([^"]*)"\s+(.+)$')

def _list_folders(conn: imaplib.IMAP4_SSL) -> list[str]:
    """Return real mailbox names from the server, avoiding locale-guessing (e.g.
    Gmail's special folders are named in the account's own language)."""
    status, data = conn.list()
    if status != 'OK':
        return []
    names = []
    for raw in data:
        if not raw:
            continue
        line = raw.decode('utf-8', 'replace') if isinstance(raw, bytes) else raw
        m = _LIST_RE.match(line)
        if not m:
            continue
        flags, _, name = m.groups()
        if '\\Noselect' in flags:
            continue
        names.append(name.strip('"'))
    return names

def _batch_store(conn: imaplib.IMAP4_SSL, uids: list[bytes], flag: str) -> None:
    for i in range(0, len(uids), 500):
        uid_str = b','.join(uids[i:i + 500])
        conn.uid('store', uid_str, '+FLAGS', flag)

# ── Notifications ──────────────────────────────────────────────────────────────
def _ps_escape(value: str) -> str:
    return value.replace("'", "''")

# The toast is built by a PowerShell script passed on the command line, and
# Windows caps a command line at 32,767 chars (WinError 206 beyond that). A toast
# only shows a few lines anyway, so cap the text well below that.
_NOTIFY_MAX_TITLE   = 200
_NOTIFY_MAX_MESSAGE = 1000

def _truncate(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[:limit - 1] + '…'

_TOAST_APP_ID = 'EmailManager'
_TOAST_GROUP_IMPORTANT = 'important'

def notify(
    title: str, message: str, url: str = '',
    tag: str = '', group: str = '', mark_read_uri: str = '',
) -> None:
    """Show a toast. A toast with the same tag+group as one already shown
    replaces it (it pops up again, but the Action Center keeps a single
    entry) instead of piling up a new one every cycle."""
    if not _notifications_enabled:
        return
    try:
        _show_toast(
            _truncate(title, _NOTIFY_MAX_TITLE),
            _truncate(message, _NOTIFY_MAX_MESSAGE),
            url, tag, group, mark_read_uri,
        )
    except Exception:
        # A failed toast must never abort email processing — otherwise the
        # email is left unread and the same failure repeats every cycle.
        _logger.exception('Could not show notification: %s', _truncate(title, 100))

def _run_powershell(ps: str) -> None:
    si = STARTUPINFO()
    si.dwFlags |= STARTF_USESHOWWINDOW
    run(
        ['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', ps],
        startupinfo=si,
        creationflags=CREATE_NO_WINDOW,
    )

def _show_toast(title: str, message: str, url: str, tag: str = '', group: str = '', mark_read_uri: str = '') -> None:
    title_ps = _ps_escape(title)
    message_ps = _ps_escape(message)

    ps = f"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] > $null
$template = [Windows.UI.Notifications.ToastTemplateType]::ToastText02
$xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent($template)
$texts = $xml.GetElementsByTagName('text')
$texts.Item(0).AppendChild($xml.CreateTextNode('{title_ps}')) > $null
$texts.Item(1).AppendChild($xml.CreateTextNode('{message_ps}')) > $null
"""
    buttons = []
    if url:
        buttons.append((t('toast.open_email'), url))
    if mark_read_uri:
        buttons.append((t('toast.mark_read'), mark_read_uri))
    if buttons:
        ps += "$actions = $xml.CreateElement('actions')\n"
        for label, uri in buttons:
            ps += f"""
$action = $xml.CreateElement('action')
$action.SetAttribute('content', '{_ps_escape(label)}')
$action.SetAttribute('arguments', '{_ps_escape(uri)}')
$action.SetAttribute('activationType', 'protocol')
$actions.AppendChild($action) > $null
"""
        ps += "$xml.DocumentElement.AppendChild($actions) > $null\n"
    ps += "$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)\n"
    if tag:
        ps += f"$toast.Tag = '{_ps_escape(tag)}'\n"
    if group:
        ps += f"$toast.Group = '{_ps_escape(group)}'\n"
    ps += f"""
$notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{_TOAST_APP_ID}')
$notifier.Show($toast)
"""
    _run_powershell(ps)

def _remove_toasts(tags: list[str], group: str) -> None:
    """Take toasts out of the Action Center (e.g. the email was read elsewhere)."""
    if not tags:
        return
    lines = [
        '[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] > $null',
        '$history = [Windows.UI.Notifications.ToastNotificationManager]::History',
    ]
    for tag in tags:
        lines.append(
            f"try {{ $history.Remove('{_ps_escape(tag)}', '{_ps_escape(group)}', '{_TOAST_APP_ID}') }} catch {{}}"
        )
    try:
        _run_powershell('\n'.join(lines))
    except Exception:
        _logger.exception('Could not remove %d toast(s) from the Action Center', len(tags))

# ── Important-email toasts: replace in place + "Mark as read" button ─────────
# Each important email gets a stable toast tag (account + UID), so the repeat
# alert every cycle replaces the previous toast instead of stacking a new one.
#
# The "Mark as read" button launches a custom URI scheme registered under
# HKCU\Software\Classes. Windows runs this exe with --toast-action <uri>; that
# short-lived process forwards the click to the running instance over the
# local Flask port and exits. The URI carries only a random token (valid for
# this process's lifetime), never the account or UID, so a web page poking at
# 127.0.0.1 can't mark arbitrary mail as read.
_TOAST_SCHEME = 'emailmanager-action'
_toast_lock = threading.Lock()
_toast_tokens: dict[tuple[str, str], str] = {}       # (account, uid) -> token
_toast_targets: dict[str, tuple[str, str]] = {}      # token -> (account, uid)
_shown_important: dict[str, set[str]] = {}           # account -> UIDs with a toast up
_marked_read: set[tuple[str, str]] = set()           # read via toast, don't re-alert

def _toast_tag(account: str, uid: str) -> str:
    # Tags are capped at 16 chars on older Windows 10 builds.
    return hashlib.sha1(f'{account}\0{uid}'.encode('utf-8')).hexdigest()[:16]

def _toast_token(account: str, uid: str) -> str:
    with _toast_lock:
        token = _toast_tokens.get((account, uid))
        if token is None:
            token = secrets.token_urlsafe(16)
            _toast_tokens[(account, uid)] = token
            _toast_targets[token] = (account, uid)
        return token

def _forget_toast(account: str, uid: str) -> None:
    with _toast_lock:
        token = _toast_tokens.pop((account, uid), None)
        if token:
            _toast_targets.pop(token, None)

def _sync_important_toasts(account: str, current_uids: set[str]) -> None:
    """Drop toasts for important emails that are no longer unread."""
    with _toast_lock:
        previous = _shown_important.get(account, set())
        _shown_important[account] = set(current_uids)
        stale = previous - current_uids
        for item in [k for k in _marked_read if k[0] == account and k[1] not in current_uids]:
            _marked_read.discard(item)
    for uid in stale:
        _forget_toast(account, uid)
    if stale:
        _logger.info('[%s] %d important email(s) no longer unread — clearing their toast(s)', account, len(stale))
        _remove_toasts([_toast_tag(account, uid) for uid in stale], _TOAST_GROUP_IMPORTANT)

def _mark_read_from_toast(token: str) -> tuple[bool, str]:
    with _toast_lock:
        target = _toast_targets.get(token)
    if not target:
        return False, t('err.toast_expired')
    account, uid = target

    config = read_config()
    acct_cfg = next((a for a in config.get('accounts', []) if a.get('nome') == account), None)
    if not acct_cfg:
        return False, t('err.account_not_found_named', account=account)

    with EzReader(acct_cfg['imap'], acct_cfg['account']) as r:
        ok = r.mark_as_read(EzMail(uid=uid, sender='', subject='', body=''))
    if not ok:
        return False, t('err.mark_read_failed', account=account)

    with _toast_lock:
        _marked_read.add((account, uid))
        _shown_important.get(account, set()).discard(uid)
    _forget_toast(account, uid)
    _remove_toasts([_toast_tag(account, uid)], _TOAST_GROUP_IMPORTANT)
    _logger.info('[%s] Marked as read from notification (UID %s)', account, uid)
    return True, ''

def register_toast_protocol() -> None:
    """(Re)register the emailmanager-action: URI scheme for the current exe."""
    if IS_FROZEN:
        command = f'"{sys.executable}" --toast-action "%1"'
    else:
        pythonw = os.path.join(os.path.dirname(sys.executable), 'pythonw.exe')
        interpreter = pythonw if os.path.exists(pythonw) else sys.executable
        command = f'"{interpreter}" "{os.path.abspath(__file__)}" --toast-action "%1"'
    base = rf'Software\Classes\{_TOAST_SCHEME}'
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, base) as key:
            winreg.SetValueEx(key, '', 0, winreg.REG_SZ, 'URL:EmailManager notification action')
            winreg.SetValueEx(key, 'URL Protocol', 0, winreg.REG_SZ, '')
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, base + r'\shell\open\command') as key:
            winreg.SetValueEx(key, '', 0, winreg.REG_SZ, command)
    except OSError:
        _logger.exception('Could not register the %s: URI scheme', _TOAST_SCHEME)

def _handle_toast_action_cli(uri: str) -> None:
    """Entry point of the short-lived process Windows launches for a toast button."""
    import urllib.request, urllib.error
    # uri looks like "emailmanager-action:read/<token>" (possibly with a trailing slash)
    payload = uri.split(':', 1)[1] if ':' in uri else uri
    action, _, token = payload.strip('/').partition('/')
    body = json.dumps({'action': action, 'token': token.strip('/')}).encode('utf-8')
    req = urllib.request.Request(
        f'http://127.0.0.1:{FLASK_PORT}/api/toast-action', data=body,
        headers={'Content-Type': 'application/json'}, method='POST',
    )
    try:
        urllib.request.urlopen(req, timeout=60).read()
    except urllib.error.HTTPError:
        pass  # the running instance already reported the problem with a toast
    except Exception as exc:
        _logger.warning('Toast action %r could not reach the running instance: %s', action, exc)
        _show_toast('EmailManager', t('toast.not_running'), '')

def _within_notify_window(date: _dt | None, max_age_days: int) -> bool:
    """True if the email is recent enough to warrant a notification.

    Mailboxes can carry days/weeks of unread backlog (first run, a stretch
    offline, etc.) — without this, EmailManager would fire a notification
    for every one of them at once. 0 disables the limit."""
    if not date or max_age_days <= 0:
        return True
    now = _dt.now(date.tzinfo) if date.tzinfo else _dt.now()
    return (now - date) <= _timedelta(days=max_age_days)

# ── Email processing ───────────────────────────────────────────────────────────
def _email_toast_text(sender: str, email: EzMail) -> str:
    message = t('toast.email_summary', sender=sender, subject=email.subject)
    body = email.body.lower()
    # Verification codes: show the body so the code can be read from the toast.
    if ' code ' in body or ' código ' in body:
        message += t('toast.email_body', body=email.body.replace('\n', ' '))
    return message

def process_account(
    name: str, reader: EzReader, url: str,
    black_list: list[str], white_list: list[str], important_list: list[str],
    notify_enabled: bool = True, notify_non_important: bool = True,
    notify_max_age_days: int = 5,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        'status': 'checking',
        'checked_at': _dt.now().isoformat(timespec='seconds'),
        'unread': 0,
        'notified': 0,
        'silenced': 0,
        'trashed': 0,
        'error': None,
    }
    _logger.debug('Checking account: %s', name)
    important_uids: set[str] = set()
    try:
        with reader as r:
            emails: list[EzMail] = r.fetch_unread()
            result['unread'] = len(emails)
            _logger.info('[%s] %d unread email(s) found', name, len(emails))
            for email in emails:
                sender = findall(r"<(.*?)>", email.sender)[0] if '<' in email.sender else email.sender
                _logger.debug('[%s] Processing — from: %s | subject: %s', name, sender, email.subject)
                recent = _within_notify_window(email.date, notify_max_age_days)

                if any(b in sender for b in black_list):
                    _logger.info('[%s] BLACKLISTED — trashed: %s', name, sender)
                    r.move_to_trash(email)
                    result['trashed'] += 1
                    continue

                if any(i in sender for i in important_list):
                    uid = str(email.uid)
                    with _toast_lock:
                        already_marked = (name, uid) in _marked_read
                    if already_marked:
                        # Marked read from the toast while this cycle was fetching.
                        important_uids.add(uid)
                        continue
                    message = _email_toast_text(sender, email)
                    if notify_enabled and recent:
                        _logger.info('[%s] IMPORTANT — notifying (left unread): %s', name, sender)
                        important_uids.add(uid)
                        notify(
                            t('toast.new_email', name=name), message, url,
                            tag=_toast_tag(name, uid), group=_TOAST_GROUP_IMPORTANT,
                            mark_read_uri=f'{_TOAST_SCHEME}:read/{_toast_token(name, uid)}',
                        )
                        result['notified'] += 1
                    else:
                        _logger.info('[%s] IMPORTANT — notification suppressed, left unread: %s', name, sender)
                        result['silenced'] += 1
                    continue  # intentionally NOT marking as read

                if white_list and not any(w in sender for w in white_list):
                    _logger.info('[%s] NOT IN WHITELIST — silenced: %s', name, sender)
                    r.mark_as_read(email)
                    result['silenced'] += 1
                    continue

                message = _email_toast_text(sender, email)

                if notify_enabled and notify_non_important and recent:
                    _logger.info('[%s] NOTIFYING — from: %s | subject: %s', name, sender, email.subject)
                    notify(t('toast.new_email', name=name), message, url)
                    result['notified'] += 1
                else:
                    _logger.info('[%s] READ (no notify) — from: %s | subject: %s', name, sender, email.subject)
                    result['silenced'] += 1
                r.mark_as_read(email)
        _sync_important_toasts(name, important_uids)
        result['status'] = 'ok'
        result['checked_at'] = _dt.now().isoformat(timespec='seconds')
        return result
    except Exception as exc:
        _logger.exception('[%s] Error: %s — %s', name, type(exc).__name__, exc)
        result.update({
            'status': 'error',
            'checked_at': _dt.now().isoformat(timespec='seconds'),
            'error': f'{type(exc).__name__}: {exc}',
        })
        if notify_enabled:
            try:
                notify('EmailManager', t('toast.read_error', name=name, error=f'{type(exc).__name__}: {exc}'))
            except Exception:
                pass
        return result

def _background_loop(event: threading.Event) -> None:
    _logger.info('Background loop starting')
    try:
        config = read_config()
        readers, interval = build_readers(config)
        notify_max_age_days = int(config.get('notify_max_age_days', 5))
    except Exception as exc:
        _logger.exception('Could not load config: %s', exc)
        notify('EmailManager', t('toast.config_error', error=exc))
        return

    if not readers:
        _logger.warning('No accounts configured')
        notify('EmailManager', t('toast.no_accounts'))
        return

    cycle = 0
    while not event.is_set():
        cycle += 1
        cycle_at = _dt.now().isoformat(timespec='seconds')
        _update_runtime_state(cycle=cycle, last_cycle_at=cycle_at)
        _logger.debug('── Cycle %d ──', cycle)
        for account in readers:
            if event.is_set():
                break
            _update_account_state(account['name'], status='checking', checked_at=cycle_at)
            account_result = process_account(
                account['name'], account['reader'],
                account['url'], account['black_list'], account['white_list'], account['important_list'],
                account['notify'], account['notify_non_important'],
                notify_max_age_days,
            )
            _update_account_state(account['name'], **account_result)
        event.wait(interval)
    _logger.info('Background loop stopped')

# ── Monitoring control ─────────────────────────────────────────────────────────
def _update_icon() -> None:
    if tray_icon:
        tray_icon.icon = Image.open(ICON_ACTIVE if not stop_event.is_set() else ICON_STOPPED)

def _start() -> None:
    global stop_event, bg_thread
    if bg_thread and bg_thread.is_alive():
        _logger.debug('_start called but thread already running')
        return
    _logger.info('Starting monitoring')
    stop_event = threading.Event()
    _update_runtime_state(started_at=_dt.now().isoformat(timespec='seconds'), accounts={})
    bg_thread = threading.Thread(target=_background_loop, args=(stop_event,), daemon=True)
    bg_thread.start()
    _update_icon()
    notify('EmailManager', t('toast.started', path=LOG_PATH))

def _stop() -> None:
    _logger.info('Stopping monitoring')
    stop_event.set()
    _update_icon()
    notify('EmailManager', t('toast.stopped'))

def _restart() -> None:
    _logger.info('Restarting monitoring')
    global bg_thread
    stop_event.set()
    bg_thread = None
    _start()

# ── System tray handlers ───────────────────────────────────────────────────────
def on_toggle_notifications(_icon: Icon, _item: MenuItem) -> None:
    global _notifications_enabled
    _notifications_enabled = not _notifications_enabled
    config = read_config()
    config['notifications_enabled'] = _notifications_enabled
    write_config(config)
    _logger.info('Notifications toggled %s', 'ON' if _notifications_enabled else 'OFF')

def on_settings(_icon: Icon, _item: MenuItem) -> None:
    webbrowser.open(f'http://127.0.0.1:{FLASK_PORT}')

def on_cleanup(_icon: Icon, _item: MenuItem) -> None:
    webbrowser.open(f'http://127.0.0.1:{FLASK_PORT}/cleanup')

def on_view_log(_icon: Icon, _item: MenuItem) -> None:
    if not os.path.exists(LOG_PATH):
        notify('EmailManager', t('toast.log_missing', path=LOG_PATH))
        return
    os.startfile(LOG_PATH)

def on_start(_icon: Icon, _item: MenuItem) -> None:
    _start()

def on_restart(_icon: Icon, _item: MenuItem) -> None:
    _restart()

def on_stop(_icon: Icon, _item: MenuItem) -> None:
    _stop()

def on_exit(tray: Icon, _item: MenuItem) -> None:
    stop_event.set()
    notify('EmailManager', t('toast.exiting'))
    tray.stop()
    os._exit(0)

# ── Shared design system ─────────────────────────────────────────────────────
_BASE_CSS = r"""
  :root {
    color-scheme: dark;
    --bg:            #05060a;
    --card:           #0b0c12;
    --card-border:    rgba(70,130,200,.22);
    --card-border-hi: rgba(70,130,200,.42);
    --elevated:       #060709;
    --text:           #eef1f6;
    --text-muted:     #a7b2c2;
    --text-faint:     #5c6577;
    --accent:         #3f8ef0;
    --accent-soft:    #8fc4ff;
    --accent-dim:     rgba(63,142,240,.16);
    --accent-line:    rgba(63,142,240,.45);
    --danger:         #e0554a;
    --danger-strong:  #b23a30;
    --success:        #45c17a;
    --info:           #4fa8e8;
    --shadow-lg:      0 20px 50px -12px rgba(0,0,0,.75);
    --shadow-sm:      0 6px 18px rgba(0,0,0,.45);
  }

  *, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }

  html { color-scheme: dark; }

  body {
    font-family: 'Segoe UI Variable', 'Segoe UI', -apple-system, BlinkMacSystemFont, Roboto, sans-serif;
    background:
      radial-gradient(circle at 12% -10%, rgba(63,142,240,.16), transparent 34rem),
      radial-gradient(circle at 94% 10%, rgba(67,193,154,.08), transparent 28rem),
      var(--bg);
    color: var(--text);
    min-height: 100vh;
    padding-bottom: 96px;
    -webkit-font-smoothing: antialiased;
  }

  ::selection { background: var(--accent-dim); color: var(--accent-soft); }

  ::-webkit-scrollbar { width: 12px; height: 12px; }
  ::-webkit-scrollbar-track { background: var(--bg); }
  ::-webkit-scrollbar-thumb { background: #1c2230; border-radius: 8px; border: 3px solid var(--bg); }
  ::-webkit-scrollbar-thumb:hover { background: #29344a; }

  /* Topbar */
  .topbar {
    background: rgba(10,11,15,.72);
    backdrop-filter: blur(14px) saturate(140%);
    -webkit-backdrop-filter: blur(14px) saturate(140%);
    border-bottom: 1px solid var(--card-border);
    color: var(--text);
    padding: 16px 32px;
    display: flex;
    align-items: center;
    gap: 14px;
    position: sticky;
    top: 0;
    z-index: 50;
  }
  .topbar::after {
    content: ''; position: absolute; left: 0; right: 0; bottom: -1px; height: 1px;
    background: linear-gradient(90deg, transparent, var(--accent-line), transparent);
  }
  .topbar .brand { display: flex; align-items: center; gap: 10px; }
  .topbar .brand svg { color: var(--accent); flex-shrink: 0; }
  .topbar h1 {
    font-size: 1.15rem;
    font-weight: 700;
    letter-spacing: .01em;
    color: var(--text);
  }
  .topnav { display: flex; gap: 22px; margin-left: 30px; }
  .topnav-link {
    position: relative;
    padding: 4px 2px 14px;
    font-size: .78rem;
    font-weight: 600;
    letter-spacing: .09em;
    text-transform: uppercase;
    color: var(--text-faint);
    text-decoration: none;
    transition: color .18s;
  }
  .topnav-link::after {
    content: '';
    position: absolute; left: 0; right: 0; bottom: 0;
    height: 2px; border-radius: 2px;
    background: var(--accent);
    transform: scaleX(0);
    transition: transform .2s ease;
  }
  .topnav-link:hover  { color: var(--text-muted); }
  .topnav-link.active { color: var(--accent-soft); }
  .topnav-link.active::after { transform: scaleX(1); }

  .container { max-width: 1040px; margin: 36px auto; padding: 0 24px; }

  /* Page heading and live overview */
  .page-heading { display: flex; align-items: flex-end; justify-content: space-between; gap: 24px; margin-bottom: 22px; }
  .eyebrow { color: var(--accent-soft); text-transform: uppercase; letter-spacing: .16em; font-size: .7rem; font-weight: 700; margin-bottom: 7px; }
  .page-heading h2 { font-size: clamp(1.6rem, 3vw, 2.25rem); line-height: 1.12; letter-spacing: -.035em; }
  .page-heading p { color: var(--text-muted); font-size: .88rem; margin-top: 8px; max-width: 580px; line-height: 1.55; }
  .quick-actions { display: flex; gap: 8px; flex-shrink: 0; }
  .stats-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-bottom: 22px; }
  .stat-card { background: rgba(11,12,18,.84); border: 1px solid var(--card-border); border-radius: 12px; padding: 16px 17px; box-shadow: var(--shadow-sm); min-width: 0; }
  .stat-label { color: var(--text-faint); font-size: .68rem; font-weight: 700; letter-spacing: .1em; text-transform: uppercase; margin-bottom: 9px; }
  .stat-value { display: flex; align-items: center; gap: 8px; color: var(--text); font-size: .9rem; font-weight: 650; min-width: 0; }
  .stat-value-text { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .status-dot { width: 8px; height: 8px; border-radius: 50%; background: var(--text-faint); box-shadow: 0 0 0 4px rgba(92,101,119,.12); flex: 0 0 auto; }
  .status-dot.ok { background: var(--success); box-shadow: 0 0 0 4px rgba(69,193,122,.12), 0 0 16px rgba(69,193,122,.3); }
  .status-dot.error { background: var(--danger); box-shadow: 0 0 0 4px rgba(224,85,74,.12); }
  .status-dot.checking { background: #e5ad4c; box-shadow: 0 0 0 4px rgba(229,173,76,.12); animation: pulse 1.2s ease-in-out infinite; }
  @keyframes pulse { 50% { opacity: .45; } }

  /* Cards */
  .card {
    background: var(--card);
    border-radius: 14px;
    padding: 26px 28px;
    margin-bottom: 22px;
    border: 1px solid var(--card-border);
    box-shadow: var(--shadow-lg);
    position: relative;
  }
  .card-title {
    font-size: .74rem;
    font-weight: 700;
    color: var(--accent-soft);
    text-transform: uppercase;
    letter-spacing: .14em;
    margin-bottom: 20px;
    padding-bottom: 14px;
    border-bottom: 1px solid var(--card-border);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
  }
  .title-lead { display: flex; align-items: center; gap: 11px; }
  .title-bar { width: 3px; height: 22px; min-width: 3px; border-radius: 3px; background: var(--accent); }
  .card-title .title-note {
    font-size: .74rem; font-weight: 400; color: var(--text-faint);
    text-transform: none; letter-spacing: 0;
  }

  /* Form */
  .form-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 0 22px; }
  .form-row { display: flex; flex-direction: column; gap: 6px; margin-bottom: 16px; }
  .form-row label { font-size: .76rem; font-weight: 600; color: var(--accent-soft); letter-spacing: .02em; }
  .form-row input, .form-row textarea, .form-row select {
    padding: 9px 12px;
    border: 1px solid var(--card-border);
    border-radius: 8px;
    font-size: .87rem;
    color: var(--text);
    font-family: inherit;
    transition: border-color .15s, box-shadow .15s, background .15s;
    background: var(--elevated);
  }
  .form-row input:focus, .form-row textarea:focus, .form-row select:focus {
    outline: none;
    border-color: var(--accent);
    box-shadow: 0 0 0 3px var(--accent-dim);
  }
  .form-row select option { background: #14161f; }
  .form-row textarea { resize: vertical; min-height: 68px; line-height: 1.55; }
  .form-row-checkbox { display: flex; align-items: center; gap: 9px; margin-bottom: 16px; cursor: pointer; }
  .form-row-checkbox input[type=checkbox] { width: 16px; height: 16px; accent-color: var(--accent); cursor: pointer; flex-shrink: 0; }
  .form-row-checkbox span { font-size: .8rem; font-weight: 500; color: var(--text); }
  .hint { font-size: .72rem; color: var(--text-faint); margin-top: 1px; }
  .span-2 { grid-column: span 2; }

  /* Buttons */
  .btn {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    padding: 9px 18px;
    border-radius: 8px;
    font-size: .82rem;
    font-weight: 600;
    letter-spacing: .01em;
    cursor: pointer;
    border: 1px solid transparent;
    transition: background .18s, border-color .18s, opacity .15s, transform .1s;
    font-family: inherit;
    white-space: nowrap;
  }
  .btn svg { flex-shrink: 0; }
  .btn:active { transform: translateY(1px); }
  .btn:disabled { opacity: .4; cursor: not-allowed; transform: none; }
  .btn-icon { padding: 9px 11px; }

  .btn-primary {
    background: var(--accent);
    color: #04101f;
  }
  .btn-primary:hover:not(:disabled) { background: #2f7de0; }

  .btn-danger {
    background: var(--danger);
    color: #200604;
  }
  .btn-danger:hover:not(:disabled) { background: #c8483d; }

  .btn-outline {
    background: rgba(63,142,240,.06);
    color: var(--accent-soft);
    border-color: var(--accent-line);
  }
  .btn-outline:hover:not(:disabled) { background: var(--accent-dim); border-color: var(--accent); }

  .btn-ghost-danger {
    background: transparent;
    color: #d59892;
    border-color: transparent;
    padding: 6px 10px;
  }
  .btn-ghost-danger:hover:not(:disabled) { background: rgba(224,85,74,.12); color: #eab3ae; }

  .btn-sm { padding: 6px 13px; font-size: .76rem; }

  /* Status pill */
  #status {
    font-size: .8rem;
    font-weight: 600;
    padding: 7px 14px;
    border-radius: 999px;
    display: none;
    border: 1px solid transparent;
  }
  #status.ok   { background: rgba(69,193,122,.12); color: var(--success); border-color: rgba(69,193,122,.3); display: inline-flex; align-items: center; }
  #status.err  { background: rgba(224,85,74,.12); color: #e6928c; border-color: rgba(224,85,74,.3); display: inline-flex; align-items: center; }
  #status.info { background: rgba(127,168,201,.12); color: var(--info); border-color: rgba(127,168,201,.3); display: inline-flex; align-items: center; }

  /* Sticky bottom action bar (shared shape for save-bar / action-bar) */
  /* All bottom-bar controls are always centered as a group — a lone or a
     paired button set should sit in the visual middle, never hug an edge.
     Meta text (if any) is anchored to the right independently so it never
     throws the centering off. */
  .bottom-bar {
    position: fixed;
    bottom: 0; left: 0; right: 0;
    background: rgba(13,14,20,.82);
    backdrop-filter: blur(14px) saturate(140%);
    -webkit-backdrop-filter: blur(14px) saturate(140%);
    border-top: 1px solid var(--card-border);
    padding: 14px 32px;
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 18px;
    box-shadow: 0 -10px 30px rgba(0,0,0,.35);
    z-index: 100;
  }
  .bottom-bar .bar-actions { display: flex; align-items: center; justify-content: center; gap: 12px; }
  .bottom-bar .bar-meta {
    position: absolute; right: 32px; top: 50%; transform: translateY(-50%);
    font-size: .74rem; color: var(--text-faint); text-align: right;
  }
  .bottom-bar .bar-meta code { font-size: .73rem; color: var(--accent-soft); }
  .bottom-bar .bar-meta a { color: var(--accent-soft); text-decoration: none; }
  .bottom-bar .bar-meta a:hover { text-decoration: underline; }

  @media (max-width: 560px) {
    .form-grid { grid-template-columns: 1fr; }
    .span-2 { grid-column: span 1; }
    .bottom-bar { flex-direction: column; align-items: stretch; }
    .bottom-bar .bar-meta { position: static; transform: none; text-align: center; }
  }
  @media (max-width: 800px) {
    .stats-grid { grid-template-columns: 1fr 1fr; }
    .page-heading { align-items: flex-start; flex-direction: column; }
    .quick-actions { width: 100%; flex-wrap: wrap; }
    .topbar { padding: 14px 20px; }
    .topnav { margin-left: auto; gap: 14px; }
  }
  @media (max-width: 460px) {
    .container { padding: 0 14px; margin-top: 24px; }
    .stats-grid { grid-template-columns: 1fr; }
    .card { padding: 21px 18px; }
    .topbar h1 { display: none; }
    .topnav { margin-left: 0; }
  }
"""

# Dropped at the top of each page's <script>: the active language's strings
# (rendered by Jinja) and tr(key, {name: value}) to look one up and fill it in.
_I18N_JS = r"""const I18N = {{ strings|tojson }};
const PAGE_LANG = {{ lang|tojson }};
const LOCALE = {{ js_locale|tojson }};
function tr(key, vars = {}) {
  let text = I18N[key] ?? key;
  // A function replacement, so "$&" and the like in a value are kept literally.
  for (const [name, value] of Object.entries(vars)) text = text.replaceAll('{' + name + '}', () => String(value));
  return text;
}"""

_BRAND_SVG = r"""<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6.5 12 13l9-6.5"/><rect x="3" y="5" width="18" height="14" rx="2.5"/></svg>"""

# ── Settings page ──────────────────────────────────────────────────────────────
_SETTINGS_HTML = r"""<!DOCTYPE html>
<html lang="{{ lang }}">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>EmailManager — {{ t('nav.settings') }}</title>
<link rel="icon" type="image/x-icon" href="/favicon.ico">
<style>
""" + _BASE_CSS + r"""

  /* Account cards */
  .acct-card {
    border: 1px solid var(--card-border);
    border-radius: 11px;
    margin-bottom: 12px;
    overflow: hidden;
    transition: border-color .15s;
    background: var(--elevated);
  }
  .acct-card:hover { border-color: var(--card-border-hi); }

  .acct-header {
    display: flex;
    align-items: center;
    padding: 13px 16px;
    cursor: pointer;
    user-select: none;
    gap: 10px;
  }
  .acct-header:hover { background: rgba(91,147,209,.06); }
  .acct-health { width: 7px; height: 7px; border-radius: 50%; background: var(--text-faint); flex: 0 0 auto; }
  .acct-health.ok { background: var(--success); box-shadow: 0 0 10px rgba(69,193,122,.35); }
  .acct-health.error { background: var(--danger); }
  .acct-health.checking { background: #e5ad4c; animation: pulse 1.2s ease-in-out infinite; }
  .acct-name  { font-weight: 600; font-size: .89rem; flex: 1; color: var(--text); }
  .acct-email { font-size: .78rem; color: var(--text-faint); }
  .chevron { transition: transform .2s; color: var(--accent); flex-shrink: 0; }
  .chevron.open { transform: rotate(180deg); }

  .acct-body { padding: 4px 18px 18px; display: none; }
  .acct-body.open { display: block; }
  .acct-footer { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding-top: 12px; border-top: 1px dashed var(--card-border); margin-top: 4px; }
  .acct-footer-actions { display: flex; gap: 8px; }
  .connection-status { color: var(--text-faint); font-size: .75rem; min-height: 1.1em; }
  .connection-status.ok { color: var(--success); }
  .connection-status.err { color: #e6928c; }
  .password-wrap { display: flex; position: relative; }
  .password-wrap input { width: 100%; padding-right: 42px; }
  .password-toggle { position: absolute; right: 5px; top: 50%; transform: translateY(-50%); border: 0; background: transparent; color: var(--text-faint); padding: 6px; cursor: pointer; border-radius: 6px; line-height: 0; }
  .password-toggle:hover { color: var(--accent-soft); background: var(--accent-dim); }
  .dirty-indicator { color: #e5ad4c; display: none; }
  .dirty-indicator.show { display: inline; }
</style>
</head>
<body>

<div class="topbar">
  <div class="brand">""" + _BRAND_SVG + r"""<h1>EmailManager</h1></div>
  <nav class="topnav">
    <a href="/" class="topnav-link active">{{ t('nav.settings') }}</a>
    <a href="/cleanup" class="topnav-link">{{ t('nav.cleanup') }}</a>
  </nav>
</div>

<div class="container">

  <section class="page-heading">
    <div>
      <div class="eyebrow">{{ t('s.eyebrow') }}</div>
      <h2>{{ t('s.headline') }}</h2>
      <p>{{ t('s.intro') }}</p>
    </div>
    <div class="quick-actions">
      <button class="btn btn-outline btn-sm" id="notifications-btn" onclick="monitorAction('toggle_notifications')">{{ t('s.notifications') }}</button>
      <button class="btn btn-outline btn-sm" id="monitor-btn" onclick="monitorAction('stop')">{{ t('action.stop') }}</button>
      <button class="btn btn-outline btn-sm" onclick="monitorAction('restart')">{{ t('action.restart') }}</button>
    </div>
  </section>

  <section class="stats-grid" aria-label="{{ t('s.status_aria') }}">
    <div class="stat-card"><div class="stat-label">{{ t('s.monitoring') }}</div><div class="stat-value"><span id="monitor-dot" class="status-dot"></span><span id="monitor-value" class="stat-value-text">{{ t('ui.loading') }}</span></div></div>
    <div class="stat-card"><div class="stat-label">{{ t('s.notifications') }}</div><div class="stat-value"><span id="notification-dot" class="status-dot"></span><span id="notification-value" class="stat-value-text">{{ t('ui.loading') }}</span></div></div>
    <div class="stat-card"><div class="stat-label">{{ t('s.accounts') }}</div><div class="stat-value"><span class="status-dot ok"></span><span id="account-count" class="stat-value-text">{{ t('s.n_configured', n=0) }}</span></div></div>
    <div class="stat-card"><div class="stat-label">{{ t('s.last_check') }}</div><div class="stat-value"><span class="status-dot" id="cycle-dot"></span><span id="last-cycle" class="stat-value-text">{{ t('s.not_yet') }}</span></div></div>
  </section>

  <div class="card">
    <div class="card-title"><span class="title-lead"><span class="title-bar"></span>{{ t('s.general') }}</span></div>
    <div class="form-grid">
      <div class="form-row">
        <label for="interval">{{ t('s.interval') }}</label>
        <input type="number" id="interval" min="10" step="5" value="30">
        <span class="hint">{{ t('s.interval_hint') }}</span>
      </div>
      <div class="form-row">
        <label for="notify_max_age_days">{{ t('s.max_age') }}</label>
        <input type="number" id="notify_max_age_days" min="0" step="1" value="5">
        <span class="hint">{{ t('s.max_age_hint') }}</span>
      </div>
      <div class="form-row">
        <label for="language">{{ t('s.language') }}</label>
        <select id="language">
          <option value="en"{% if lang == 'en' %} selected{% endif %}>English</option>
          <option value="pt-BR"{% if lang == 'pt-BR' %} selected{% endif %}>Português (Brasil)</option>
        </select>
        <span class="hint">{{ t('s.language_hint') }}</span>
      </div>
    </div>
    <label class="form-row-checkbox" style="margin-top:2px">
      <input type="checkbox" id="start_with_windows">
      <span>{{ t('s.start_with_windows') }}</span>
    </label>
  </div>

  <div class="card">
    <div class="card-title">
      <span class="title-lead"><span class="title-bar"></span>{{ t('s.email_accounts') }}</span>
      <button class="btn btn-outline btn-sm" onclick="addAccount()">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M12 5v14M5 12h14"/></svg>
        {{ t('s.add_account') }}
      </button>
    </div>
    <div id="accounts-list"></div>
    <div id="no-accounts" style="text-align:center;padding:30px 0;color:var(--text-faint);font-size:.86rem;display:none">
      {{ t('s.no_accounts') }}
    </div>
  </div>

</div>

<div class="bottom-bar">
  <div class="bar-actions">
    <button class="btn btn-primary" id="save-btn" onclick="saveSettings()">
      <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2Z"/><path d="M17 21v-8H7v8M7 3v5h8"/></svg>
      {{ t('s.save') }}
    </button>
    <span id="status"></span>
  </div>
  <span class="bar-meta">
    Log: <code>{{ log_path }}</code><br>
    <span id="dirty-indicator" class="dirty-indicator">{{ t('s.unsaved') }} &nbsp;·&nbsp;</span>
    {{ t('s.save_restarts') }} &nbsp;·&nbsp;
    v{{ version }} &nbsp;·&nbsp;
    <a href="{{ releases_url }}" target="_blank" rel="noopener">{{ t('s.check_updates') }}</a>
  </span>
</div>

<template id="acct-tpl">
  <div class="acct-card">
    <div class="acct-header" onclick="toggleAcct(this)">
      <span class="acct-health" title="{{ t('s.no_recent_check') }}"></span>
      <span class="acct-name">{{ t('s.new_account') }}</span>
      <span class="acct-email"></span>
      <svg class="chevron open" width="16" height="16" viewBox="0 0 24 24" fill="none"
           stroke="currentColor" stroke-width="2.5">
        <path d="m6 9 6 6 6-6"/>
      </svg>
    </div>
    <div class="acct-body open">
      <div class="form-grid">
        <div class="form-row">
          <label>{{ t('s.account_name') }}</label>
          <input type="text" name="nome" placeholder="{{ t('s.account_name_ph') }}" autocomplete="off" required>
        </div>
        <label class="form-row-checkbox span-2">
          <input type="checkbox" name="notify" checked>
          <span>{{ t('s.notify_account') }}</span>
        </label>
        <label class="form-row-checkbox span-2">
          <input type="checkbox" name="notify_non_important" checked>
          <span>{{ t('s.notify_non_important') }}</span>
        </label>
        <div class="form-row">
          <label>{{ t('s.url') }}</label>
          <input type="url" name="url" placeholder="https://mail.google.com" value="https://mail.google.com">
          <span class="hint">{{ t('s.url_hint') }}</span>
        </div>
        <div class="form-row">
          <label>{{ t('s.email') }}</label>
          <input type="email" name="email" placeholder="{{ t('s.email_ph') }}" autocomplete="off" required>
        </div>
        <div class="form-row">
          <label>{{ t('s.password') }}</label>
          <div class="password-wrap">
            <input type="password" name="auth_value" placeholder="••••••••" autocomplete="new-password" required>
            <button class="password-toggle" type="button" onclick="togglePassword(this)" title="{{ t('s.show_password') }}" aria-label="{{ t('s.show_password') }}">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/></svg>
            </button>
          </div>
        </div>
        <div class="form-row">
          <label>{{ t('s.imap_server') }}</label>
          <input type="text" name="imap_server" placeholder="imap.gmail.com" value="imap.gmail.com" required>
        </div>
        <div class="form-row">
          <label>{{ t('s.imap_port') }}</label>
          <input type="number" name="imap_port" value="993" min="1" max="65535" required>
        </div>
        <label class="form-row-checkbox span-2">
          <input type="checkbox" name="verify_ssl" checked>
          <span>{{ t('s.verify_ssl') }}</span>
        </label>
        <div class="form-row span-2">
          <label>{{ t('s.blacklist') }}</label>
          <textarea name="black_list" placeholder="noreply@spam.com&#10;ads@newsletter.com"></textarea>
          <span class="hint">{{ t('s.blacklist_hint') }}</span>
        </div>
        <div class="form-row span-2">
          <label>{{ t('s.whitelist') }}</label>
          <textarea name="white_list" placeholder="boss@company.com&#10;client@partner.com"></textarea>
          <span class="hint">{{ t('s.whitelist_hint') }}</span>
        </div>
        <div class="form-row span-2">
          <label style="color:var(--accent-soft)">{{ t('s.importants') }}</label>
          <textarea name="important_list" placeholder="ceo@company.com&#10;@vip-domain.com" style="border-color:var(--accent-line)"></textarea>
          <span class="hint">{{ t('s.importants_hint')|safe }}</span>
        </div>
      </div>
      <div class="acct-footer">
        <span class="connection-status"></span>
        <div class="acct-footer-actions">
          <button class="btn btn-outline btn-sm" onclick="testConnection(this)">{{ t('s.test_connection') }}</button>
          <button class="btn btn-ghost-danger btn-sm" onclick="removeAcct(this)">
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2m3 0-1 14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2L4 6"/></svg>
            {{ t('s.remove') }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<script>
""" + _I18N_JS + r"""
let configLoaded = false;
let isDirty = false;

function setDirty(value = true) {
  if (!configLoaded && value) return;
  isDirty = value;
  document.getElementById('dirty-indicator').classList.toggle('show', value);
}

function showStatus(message, cls = '', autoHide = true) {
  const el = document.getElementById('status');
  el.className = cls;
  el.textContent = message;
  if (autoHide && message) setTimeout(() => {
    if (el.textContent === message) { el.className = ''; el.textContent = ''; }
  }, 4500);
}

function toggleAcct(header) {
  const body    = header.nextElementSibling;
  const chevron = header.querySelector('.chevron');
  const isOpen  = body.classList.toggle('open');
  chevron.classList.toggle('open', isOpen);
}

function updateHeader(card) {
  const nome  = card.querySelector('[name=nome]').value  || tr('s.new_account');
  const email = card.querySelector('[name=email]').value || '';
  card.querySelector('.acct-name').textContent  = nome;
  card.querySelector('.acct-email').textContent = email;
}

document.addEventListener('input', e => {
  const card = e.target.closest('.acct-card');
  if (card) updateHeader(card);
  setDirty();
});
document.addEventListener('change', () => setDirty());

function syncEmpty() {
  const empty = document.getElementById('no-accounts');
  const has   = document.querySelectorAll('.acct-card').length > 0;
  empty.style.display = has ? 'none' : 'block';
  document.getElementById('account-count').textContent = tr('s.n_configured', {n: document.querySelectorAll('.acct-card').length});
}

function appendCard(acct) {
  const frag = document.getElementById('acct-tpl').content.cloneNode(true);
  const card = frag.querySelector('.acct-card');

  if (acct) {
    card.querySelector('[name=nome]').value        = acct.nome                  || '';
    card.querySelector('[name=url]').value         = acct.url                   || '';
    card.querySelector('[name=email]').value       = acct.account?.email        || '';
    card.querySelector('[name=auth_value]').value  = acct.account?.auth_value   || '';
    card.querySelector('[name=imap_server]').value = acct.imap?.server          || '';
    card.querySelector('[name=imap_port]').value   = acct.imap?.port            || 993;
    card.querySelector('[name=verify_ssl]').checked = acct.imap?.verify_ssl     !== false;
    card.querySelector('[name=black_list]').value     = (acct.black_list     || []).join('\n');
    card.querySelector('[name=white_list]').value     = (acct.white_list     || []).join('\n');
    card.querySelector('[name=important_list]').value = (acct.important_list || []).join('\n');
    card.querySelector('[name=notify]').checked                 = acct.notify                 !== false;
    card.querySelector('[name=notify_non_important]').checked   = acct.notify_non_important    !== false;
  }

  document.getElementById('accounts-list').appendChild(card);
  updateHeader(document.querySelector('.acct-card:last-child'));
  syncEmpty();
}

function addAccount() {
  appendCard(null);
  setDirty();
  const card = document.querySelector('.acct-card:last-child');
  card.scrollIntoView({ behavior: 'smooth', block: 'center' });
  card.querySelector('[name=nome]').focus();
}

function removeAcct(btn) {
  const name = btn.closest('.acct-card').querySelector('[name=nome]').value || tr('s.this_account');
  if (!confirm(tr('s.confirm_remove', {name}))) return;
  btn.closest('.acct-card').remove();
  syncEmpty();
  setDirty();
}

function togglePassword(btn) {
  const input = btn.previousElementSibling;
  const show = input.type === 'password';
  input.type = show ? 'text' : 'password';
  btn.title = show ? tr('s.hide_password') : tr('s.show_password');
  btn.setAttribute('aria-label', btn.title);
}

function readCard(card) {
  const v     = name => card.querySelector(`[name=${name}]`).value.trim();
  const lines = val  => val.split('\n').map(s => s.trim()).filter(Boolean);
  const c     = name => card.querySelector(`[name=${name}]`).checked;
  return {
    nome: v('nome'),
    url:  v('url'),
    account: { email: v('email'), auth_value: v('auth_value'), auth_type: 'password' },
    imap:    { server: v('imap_server'), port: parseInt(v('imap_port')) || 993, verify_ssl: c('verify_ssl') },
    black_list:     lines(v('black_list')),
    white_list:     lines(v('white_list')),
    important_list: lines(v('important_list')),
    notify:               c('notify'),
    notify_non_important: c('notify_non_important'),
  };
}

async function loadConfig() {
  try {
    const res    = await fetch('/api/config');
    const config = await res.json();
    document.getElementById('interval').value = config.interval || 30;
    document.getElementById('notify_max_age_days').value = config.notify_max_age_days ?? 5;
    document.getElementById('start_with_windows').checked = !!config.start_with_windows;
    (config.accounts || []).forEach(appendCard);
    syncEmpty();
    configLoaded = true;
    setDirty(false);
  } catch {
    showStatus(tr('s.load_failed'), 'err', false);
  }
}

function validateSettings() {
  const invalid = Array.from(document.querySelectorAll('input[required]')).find(input => !input.checkValidity());
  if (invalid) {
    const body = invalid.closest('.acct-body');
    if (body) {
      body.classList.add('open');
      body.previousElementSibling.querySelector('.chevron').classList.add('open');
    }
    invalid.reportValidity();
    invalid.focus();
    return false;
  }
  const names = Array.from(document.querySelectorAll('[name=nome]')).map(el => el.value.trim().toLowerCase());
  if (new Set(names).size !== names.length) {
    showStatus(tr('s.names_unique'), 'err');
    return false;
  }
  return true;
}

async function testConnection(btn) {
  const card = btn.closest('.acct-card');
  const status = card.querySelector('.connection-status');
  const required = Array.from(card.querySelectorAll('input[required]')).find(input => !input.checkValidity());
  if (required) { required.reportValidity(); required.focus(); return; }
  const original = btn.textContent;
  btn.disabled = true;
  btn.textContent = tr('s.testing');
  status.className = 'connection-status';
  status.textContent = tr('s.connecting');
  try {
    const res = await fetch('/api/test-connection', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({account: readCard(card)}),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || tr('s.connection_failed'));
    status.className = 'connection-status ok';
    status.textContent = tr('s.connected', {n: data.folders});
  } catch (error) {
    status.className = 'connection-status err';
    status.textContent = `✗ ${error.message}`;
  } finally {
    btn.disabled = false;
    btn.textContent = original;
  }
}

function formatCheckTime(value) {
  if (!value) return tr('s.not_yet');
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString(LOCALE, {month:'short', day:'2-digit', hour:'2-digit', minute:'2-digit'});
}

async function loadRuntimeStatus() {
  try {
    const res = await fetch('/api/status', {cache:'no-store'});
    const state = await res.json();
    const running = !!state.monitoring;
    const notifications = !!state.notifications_enabled;
    document.getElementById('monitor-value').textContent = running ? tr('s.active') : tr('s.stopped');
    document.getElementById('monitor-dot').className = `status-dot ${running ? 'ok' : 'error'}`;
    document.getElementById('notification-value').textContent = notifications ? tr('s.enabled') : tr('s.muted');
    document.getElementById('notification-dot').className = `status-dot ${notifications ? 'ok' : 'error'}`;
    document.getElementById('notifications-btn').textContent = notifications ? tr('s.mute_notifications') : tr('s.enable_notifications');
    const monitorBtn = document.getElementById('monitor-btn');
    monitorBtn.textContent = running ? tr('action.stop') : tr('action.start');
    monitorBtn.onclick = () => monitorAction(running ? 'stop' : 'start');
    document.getElementById('last-cycle').textContent = formatCheckTime(state.last_cycle_at);
    document.getElementById('cycle-dot').className = `status-dot ${state.last_cycle_at ? 'ok' : ''}`;

    document.querySelectorAll('.acct-card').forEach(card => {
      const name = card.querySelector('[name=nome]').value;
      const accountState = (state.accounts || []).find(item => item.name === name);
      const dot = card.querySelector('.acct-health');
      dot.className = `acct-health ${accountState?.status || ''}`;
      dot.title = accountState
        ? `${tr('s.status_' + accountState.status)} · ${formatCheckTime(accountState.checked_at)}${accountState.error ? ' · ' + accountState.error : ''}`
        : tr('s.no_recent_check');
    });
  } catch {
    document.getElementById('monitor-value').textContent = tr('s.unavailable');
    document.getElementById('monitor-dot').className = 'status-dot error';
  }
}

async function monitorAction(action) {
  showStatus(action === 'toggle_notifications' ? tr('s.updating_notifications') : tr('s.updating_monitoring'), 'info', false);
  try {
    const res = await fetch('/api/monitoring', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({action}),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || tr('s.action_failed'));
    showStatus(tr('s.updated'), 'ok');
    setTimeout(loadRuntimeStatus, action === 'restart' ? 500 : 100);
  } catch (error) {
    showStatus(`✗ ${error.message}`, 'err');
  }
}

async function saveSettings() {
  if (!validateSettings()) return;
  const payload = {
    interval: parseInt(document.getElementById('interval').value) || 30,
    notify_max_age_days: parseInt(document.getElementById('notify_max_age_days').value) || 0,
    start_with_windows: document.getElementById('start_with_windows').checked,
    language: document.getElementById('language').value,
    accounts: Array.from(document.querySelectorAll('.acct-card')).map(readCard),
  };

  const saveBtn = document.getElementById('save-btn');
  saveBtn.disabled = true;
  showStatus(tr('s.saving'), 'info', false);

  try {
    const res  = await fetch('/api/config', {
      method:  'POST',
      headers: { 'Content-Type': 'application/json' },
      body:    JSON.stringify(payload),
    });
    const data = await res.json();
    if (res.ok) {
      setDirty(false);
      if (data.language && data.language !== PAGE_LANG) { location.reload(); return; }
      showStatus(tr('s.saved'), 'ok');
      setTimeout(loadRuntimeStatus, 600);
    } else {
      showStatus('✗ ' + (data.error || tr('ui.unknown_error')), 'err');
    }
  } catch {
    showStatus('✗ ' + tr('ui.unreachable'), 'err');
  } finally {
    saveBtn.disabled = false;
  }
}

loadConfig();
loadRuntimeStatus();
setInterval(loadRuntimeStatus, 5000);
window.addEventListener('beforeunload', event => {
  if (!isDirty) return;
  event.preventDefault();
  event.returnValue = '';
});
document.addEventListener('keydown', event => {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
    event.preventDefault();
    saveSettings();
  }
});
</script>
</body>
</html>"""

# ── Cleanup page ───────────────────────────────────────────────────────────────
_CLEANUP_HTML = r"""<!DOCTYPE html>
<html lang="{{ lang }}">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>EmailManager — {{ t('nav.cleanup') }}</title>
<link rel="icon" type="image/x-icon" href="/favicon.ico">
<style>
""" + _BASE_CSS + r"""

  /* Results table */
  .results-wrap { overflow-x: auto; margin-top: 4px; border-radius: 8px; }
  table { width: 100%; border-collapse: collapse; font-size: .82rem; }
  thead th {
    text-align: left; padding: 9px 12px; font-weight: 600;
    color: var(--text-faint); border-bottom: 1px solid var(--card-border);
    text-transform: uppercase; font-size: .7rem; letter-spacing: .08em;
  }
  tbody tr { border-bottom: 1px solid rgba(255,255,255,.04); }
  tbody tr:hover { background: rgba(91,147,209,.05); }
  tbody td { padding: 8px 12px; color: var(--text-muted); max-width: 320px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .badge {
    display: inline-block; padding: 3px 10px; border-radius: 999px;
    font-size: .72rem; font-weight: 700; background: var(--accent-dim); color: var(--accent-soft);
    border: 1px solid var(--accent-line);
  }
  .warn-box {
    background: rgba(224,85,74,.1); border: 1px solid rgba(224,85,74,.32);
    color: #e29d97; border-radius: 8px; padding: 11px 15px;
    font-size: .82rem; margin-top: 4px; margin-bottom: 14px; display: none;
  }
</style>
</head>
<body>

<div class="topbar">
  <div class="brand">""" + _BRAND_SVG + r"""<h1>EmailManager</h1></div>
  <nav class="topnav">
    <a href="/" class="topnav-link">{{ t('nav.settings') }}</a>
    <a href="/cleanup" class="topnav-link active">{{ t('nav.cleanup') }}</a>
  </nav>
</div>

<div class="container">

  <section class="page-heading">
    <div>
      <div class="eyebrow">{{ t('c.eyebrow') }}</div>
      <h2>{{ t('c.headline') }}</h2>
      <p>{{ t('c.intro') }}</p>
    </div>
  </section>

  <div class="card">
    <div class="card-title"><span class="title-lead"><span class="title-bar"></span>{{ t('c.target') }}</span></div>
    <div class="form-grid">
      <div class="form-row">
        <label for="account">{{ t('c.account') }}</label>
        <select id="account"><option value="">{{ t('c.select_account') }}</option></select>
      </div>
      <div class="form-row">
        <label for="folder">{{ t('c.folder') }}</label>
        <select id="folder"><option value="INBOX">INBOX</option></select>
        <span class="hint" id="folder-hint">{{ t('c.folder_hint') }}</span>
      </div>
    </div>
  </div>

  <div class="card">
    <div class="card-title"><span class="title-lead"><span class="title-bar"></span>{{ t('c.filters') }}</span> <span class="title-note">{{ t('c.filters_note') }}</span></div>
    <div class="form-grid">
      <div class="form-row span-2">
        <label for="sender">{{ t('c.sender') }}</label>
        <input type="text" id="sender" placeholder="{{ t('c.sender_ph') }}">
      </div>
      <div class="form-row">
        <label for="date_from">{{ t('c.date_from') }}</label>
        <input type="date" id="date_from">
      </div>
      <div class="form-row">
        <label for="date_to">{{ t('c.date_to') }}</label>
        <input type="date" id="date_to">
      </div>
    </div>
  </div>

  <div id="results-card" class="card" style="display:none">
    <div class="card-title">
      <span class="title-lead"><span class="title-bar"></span>{{ t('c.results') }}&nbsp;&nbsp;<span class="badge" id="results-count">0</span></span>
      <span class="title-note" id="preview-note"></span>
    </div>
    <div id="warn-box" class="warn-box">
      {{ t('c.warning') }}
    </div>
    <div class="results-wrap">
      <table>
        <thead><tr><th>{{ t('c.col_from') }}</th><th>{{ t('c.col_subject') }}</th><th>{{ t('c.col_date') }}</th></tr></thead>
        <tbody id="results-body"></tbody>
      </table>
    </div>
  </div>

</div>

<div class="bottom-bar">
  <div class="bar-actions">
    <button class="btn btn-outline" id="preview-btn" onclick="doPreview()">
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/></svg>
      {{ t('c.preview') }}
    </button>
    <button class="btn btn-danger" id="delete-btn" style="display:none" onclick="doDelete()">
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2m3 0-1 14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2L4 6"/></svg>
      {{ t('c.delete_pre') }} <span id="delete-count">0</span> {{ t('c.delete_post') }}
    </button>
    <span id="status"></span>
  </div>
</div>

<script>
""" + _I18N_JS + r"""
let totalFound = 0;
let previewSignature = '';

async function loadAccounts() {
  const res = await fetch('/api/config');
  const cfg = await res.json();
  const sel = document.getElementById('account');
  (cfg.accounts || []).forEach(a => {
    const o = document.createElement('option');
    o.value = a.nome;
    o.textContent = `${a.nome}  (${a.account?.email || ''})`;
    sel.appendChild(o);
  });
  sel.addEventListener('change', loadFolders);
}

async function loadFolders() {
  const acct = document.getElementById('account').value;
  const sel  = document.getElementById('folder');
  const hint = document.getElementById('folder-hint');
  sel.innerHTML = '<option value="INBOX">INBOX</option>';
  if (!acct) { hint.textContent = tr('c.folder_hint'); return; }
  hint.textContent = tr('c.loading_folders');
  try {
    const res  = await fetch('/api/cleanup/folders', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ account: acct }),
    });
    const data = await res.json();
    if (data.error) { hint.textContent = data.error; return; }
    sel.innerHTML = '';
    (data.folders || []).forEach(f => {
      const o = document.createElement('option');
      o.value = f; o.textContent = f;
      if (f.toUpperCase() === 'INBOX') o.selected = true;
      sel.appendChild(o);
    });
    hint.textContent = tr('c.folders_found', {n: data.folders.length});
  } catch (e) {
    hint.textContent = tr('c.folders_failed');
  }
}

function payload() {
  return {
    account:   document.getElementById('account').value,
    folder:    document.getElementById('folder').value.trim() || 'INBOX',
    sender:    document.getElementById('sender').value.trim(),
    date_from: document.getElementById('date_from').value,
    date_to:   document.getElementById('date_to').value,
  };
}

function setStatus(msg, cls) {
  const el = document.getElementById('status');
  el.textContent = msg; el.className = cls;
}

function esc(s) {
  return String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#39;');
}

function invalidatePreview() {
  if (!previewSignature) return;
  previewSignature = '';
  totalFound = 0;
  document.getElementById('results-card').style.display = 'none';
  document.getElementById('delete-btn').style.display = 'none';
  setStatus(tr('c.filters_changed'), 'info');
}

async function doPreview() {
  const p = payload();
  if (!p.account) { setStatus(tr('c.select_account_first'), 'err'); return; }
  if (!p.sender && !p.date_from && !p.date_to) { setStatus(tr('err.filter_required'), 'err'); return; }
  if (p.date_from && p.date_to && p.date_from > p.date_to) {
    setStatus(tr('err.date_order'), 'err');
    return;
  }

  setStatus(tr('c.searching'), 'info');
  document.getElementById('preview-btn').disabled = true;
  document.getElementById('delete-btn').style.display = 'none';
  document.getElementById('results-card').style.display = 'none';

  try {
    const res  = await fetch('/api/cleanup/preview', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(p),
    });
    const data = await res.json();
    if (!res.ok) { setStatus(data.error || tr('ui.error'), 'err'); return; }

    totalFound = data.total;
    previewSignature = JSON.stringify(p);
    setStatus('', '');

    document.getElementById('results-count').textContent = data.total;
    document.getElementById('preview-note').textContent =
      data.total > 200 ? tr('c.showing_first', {total: data.total}) : '';

    const tbody = document.getElementById('results-body');
    tbody.innerHTML = '';
    data.preview.forEach(e => {
      const tr = document.createElement('tr');
      tr.innerHTML = `<td title="${esc(e.from)}">${esc(e.from)}</td><td title="${esc(e.subject)}">${esc(e.subject)}</td><td>${esc(e.date)}</td>`;
      tbody.appendChild(tr);
    });

    document.getElementById('results-card').style.display = 'block';
    document.getElementById('warn-box').style.display = data.total > 0 ? 'block' : 'none';

    const delBtn = document.getElementById('delete-btn');
    document.getElementById('delete-count').textContent = data.total;
    delBtn.style.display = data.total > 0 ? 'inline-flex' : 'none';
  } catch (e) {
    setStatus(tr('ui.unreachable'), 'err');
  } finally {
    document.getElementById('preview-btn').disabled = false;
  }
}

async function doDelete() {
  if (!previewSignature || JSON.stringify(payload()) !== previewSignature) {
    setStatus(tr('c.filters_changed'), 'err');
    return;
  }
  if (!confirm(tr('c.confirm_delete', {n: totalFound}))) return;

  setStatus(tr('c.deleting'), 'info');
  document.getElementById('delete-btn').disabled = true;

  try {
    const res  = await fetch('/api/cleanup/delete', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({...payload(), expected_count: totalFound}),
    });
    const data = await res.json();
    if (!res.ok) { setStatus(data.error || tr('ui.error'), 'err'); return; }

    setStatus(tr('c.deleted', {n: data.deleted}), 'ok');
    document.getElementById('results-card').style.display = 'none';
    document.getElementById('delete-btn').style.display = 'none';
    totalFound = 0;
    previewSignature = '';
  } catch (e) {
    setStatus(tr('ui.unreachable'), 'err');
  } finally {
    document.getElementById('delete-btn').disabled = false;
  }
}

loadAccounts();
['account','folder','sender','date_from','date_to'].forEach(id => {
  document.getElementById(id).addEventListener(id === 'sender' ? 'input' : 'change', invalidatePreview);
});
</script>
</body>
</html>"""

# ── Flask routes ───────────────────────────────────────────────────────────────
@web_app.route('/favicon.ico')
def favicon():
    return send_file(os.path.join(BASE_DIR, 'app.ico'), mimetype='image/vnd.microsoft.icon')

def _render_page(template: str, **context: Any) -> str:
    return render_template_string(
        template, t=t, lang=_language, strings=STRINGS[_language],
        js_locale=_JS_LOCALES.get(_language, 'en-US'), **context,
    )

@web_app.route('/')
def index():
    return _render_page(_SETTINGS_HTML, log_path=LOG_PATH, version=APP_VERSION, releases_url=RELEASES_URL)

@web_app.route('/api/config', methods=['GET'])
def api_get_config():
    return jsonify(read_config())

@web_app.route('/api/config', methods=['POST'])
def api_save_config():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': t('err.invalid_json')}), 400
    errors = _validate_config(data)
    if errors:
        return jsonify({'error': errors[0], 'errors': errors}), 400
    try:
        # The language is per-user and lives in the registry, not in data.json.
        language = _normalize_language(data.pop('language', None))
        if language and language != _language:
            save_language_setting(language)
            set_language(language)
            _logger.info('Language changed to %s', language)
        if 'notifications_enabled' not in data:
            data['notifications_enabled'] = read_config().get('notifications_enabled', True)
        write_config(data)
        set_start_with_windows(bool(data.get('start_with_windows', False)))
        threading.Thread(target=_restart, daemon=True).start()
        return jsonify({'ok': True, 'language': _language})
    except Exception as exc:
        return jsonify({'error': str(exc)}), 500

@web_app.route('/api/status', methods=['GET'])
def api_status():
    return jsonify(_runtime_snapshot())

@web_app.route('/api/monitoring', methods=['POST'])
def api_monitoring():
    global _notifications_enabled
    body = request.get_json(silent=True) or {}
    action = body.get('action', '')
    if action not in {'start', 'stop', 'restart', 'toggle_notifications'}:
        return jsonify({'error': t('err.invalid_action')}), 400

    try:
        if action == 'start':
            _start()
        elif action == 'stop':
            _stop()
        elif action == 'restart':
            threading.Thread(target=_restart, daemon=True).start()
        else:
            _notifications_enabled = not _notifications_enabled
            config = read_config()
            config['notifications_enabled'] = _notifications_enabled
            write_config(config)
            _logger.info('Notifications toggled %s from dashboard', 'ON' if _notifications_enabled else 'OFF')
        return jsonify({'ok': True, **_runtime_snapshot()})
    except Exception as exc:
        _logger.exception('Monitoring control error: %s', exc)
        return jsonify({'error': str(exc)}), 500

@web_app.route('/api/toast-action', methods=['POST'])
def api_toast_action():
    body = request.get_json(silent=True) or {}
    action = body.get('action', '')
    token = str(body.get('token', ''))
    if action != 'read' or not token:
        return jsonify({'error': t('err.invalid_action')}), 400
    try:
        ok, error = _mark_read_from_toast(token)
    except Exception as exc:
        _logger.exception('Mark-as-read from notification failed: %s', exc)
        ok, error = False, t('err.mark_read_exc', error=f'{type(exc).__name__}: {exc}')
    if not ok:
        notify('EmailManager', error)
        return jsonify({'error': error}), 400
    return jsonify({'ok': True})

@web_app.route('/api/test-connection', methods=['POST'])
def api_test_connection():
    body = request.get_json(silent=True) or {}
    account = body.get('account')
    if not isinstance(account, dict):
        return jsonify({'error': t('err.invalid_account_data')}), 400
    errors = _validate_config({'interval': 30, 'accounts': [account]})
    if errors:
        return jsonify({'error': errors[0]}), 400

    conn: imaplib.IMAP4_SSL | None = None
    try:
        conn = _imap_connect(account)
        status, _ = conn.select('INBOX', readonly=True)
        if status != 'OK':
            raise RuntimeError(t('err.inbox_unavailable'))
        folders = _list_folders(conn)
        return jsonify({'ok': True, 'folders': len(folders)})
    except Exception as exc:
        _logger.warning('Connection test failed for %s: %s', account.get('nome', '?'), exc)
        return jsonify({'error': f'{type(exc).__name__}: {exc}'}), 400
    finally:
        if conn is not None:
            try:
                conn.logout()
            except Exception:
                pass

@web_app.route('/cleanup')
def cleanup_page():
    return _render_page(_CLEANUP_HTML)

@web_app.route('/api/cleanup/folders', methods=['POST'])
def api_cleanup_folders():
    body      = request.get_json(silent=True) or {}
    acct_name = body.get('account', '')

    config   = read_config()
    acct_cfg = next((a for a in config.get('accounts', []) if a['nome'] == acct_name), None)
    if not acct_cfg:
        return jsonify({'error': t('err.account_not_found')}), 400

    try:
        conn    = _imap_connect(acct_cfg)
        folders = _list_folders(conn)
        conn.logout()
        return jsonify({'folders': folders})
    except Exception as exc:
        _logger.exception('Cleanup folders error: %s', exc)
        return jsonify({'error': str(exc)}), 500

@web_app.route('/api/cleanup/preview', methods=['POST'])
def api_cleanup_preview():
    body      = request.get_json(silent=True) or {}
    acct_name = body.get('account', '')
    folder    = body.get('folder', 'INBOX')
    sender    = body.get('sender', '')
    date_from = body.get('date_from', '')
    date_to   = body.get('date_to', '')

    filter_error = _cleanup_filter_error(sender, date_from, date_to)
    if filter_error:
        return jsonify({'error': filter_error}), 400

    config   = read_config()
    acct_cfg = next((a for a in config.get('accounts', []) if a['nome'] == acct_name), None)
    if not acct_cfg:
        return jsonify({'error': t('err.account_not_found')}), 400

    try:
        criteria = _build_criteria(sender, date_from, date_to)
        _logger.info('Cleanup preview — account: %s folder: %s criteria: %s', acct_name, folder, criteria)
        conn = _imap_connect(acct_cfg)
        status, _ = conn.select(_imap_folder(folder), readonly=True)
        if status != 'OK':
            conn.logout()
            return jsonify({'error': t('err.folder_not_found', folder=folder)}), 400
        _, data = conn.uid('search', None, criteria)
        uids    = data[0].split() if data[0] else []
        preview = _fetch_preview(conn, uids)
        conn.logout()
        _logger.info('Cleanup preview — %d email(s) found', len(uids))
        return jsonify({'total': len(uids), 'preview': preview})
    except Exception as exc:
        _logger.exception('Cleanup preview error: %s', exc)
        return jsonify({'error': str(exc)}), 500

@web_app.route('/api/cleanup/delete', methods=['POST'])
def api_cleanup_delete():
    body      = request.get_json(silent=True) or {}
    acct_name = body.get('account', '')
    folder    = body.get('folder', 'INBOX')
    sender    = body.get('sender', '')
    date_from = body.get('date_from', '')
    date_to   = body.get('date_to', '')
    expected_count = body.get('expected_count')

    filter_error = _cleanup_filter_error(sender, date_from, date_to)
    if filter_error:
        return jsonify({'error': filter_error}), 400

    config   = read_config()
    acct_cfg = next((a for a in config.get('accounts', []) if a['nome'] == acct_name), None)
    if not acct_cfg:
        return jsonify({'error': t('err.account_not_found')}), 400

    try:
        criteria = _build_criteria(sender, date_from, date_to)
        conn = _imap_connect(acct_cfg)
        status, _ = conn.select(_imap_folder(folder), readonly=False)
        if status != 'OK':
            conn.logout()
            return jsonify({'error': t('err.folder_not_found', folder=folder)}), 400
        _, data = conn.uid('search', None, criteria)
        uids    = data[0].split() if data[0] else []

        if not isinstance(expected_count, int) or expected_count != len(uids):
            conn.logout()
            return jsonify({
                'error': t('err.mailbox_changed'),
                'actual_count': len(uids),
            }), 409

        if uids:
            if folder.upper().startswith('[GMAIL]/'):
                # Gmail virtual folders require moving to Trash before expunging
                trash = _imap_folder('[Gmail]/Trash')
                for i in range(0, len(uids), 500):
                    uid_str = b','.join(uids[i:i + 500])
                    conn.uid('COPY', uid_str, trash)
                    conn.uid('STORE', uid_str, '+FLAGS', '\\Deleted')
                conn.expunge()
            else:
                _batch_store(conn, uids, '(\\Deleted)')
                conn.expunge()

        conn.logout()
        _logger.info('Cleanup delete — %d email(s) deleted from %s/%s', len(uids), acct_name, folder)
        return jsonify({'deleted': len(uids)})
    except Exception as exc:
        _logger.exception('Cleanup delete error: %s', exc)
        return jsonify({'error': str(exc)}), 500

def _run_flask() -> None:
    web_app.run(host='127.0.0.1', port=FLASK_PORT, debug=False, use_reloader=False, threaded=True)

# ── Entry point ────────────────────────────────────────────────────────────────
if __name__ == '__main__':
    if len(sys.argv) >= 3 and sys.argv[1] == '--toast-action':
        _handle_toast_action_cli(sys.argv[2])
        sys.exit(0)

    ensure_config_dir()
    _logger.info('═' * 50)
    _logger.info('EmailManager starting — log: %s', LOG_PATH)
    first_run = not os.path.exists(CONFIG_PATH)
    _startup_config = read_config()
    _notifications_enabled = _startup_config.get('notifications_enabled', True)
    set_start_with_windows(bool(_startup_config.get('start_with_windows', False)))
    register_toast_protocol()

    flask_thread = threading.Thread(target=_run_flask, daemon=True)
    flask_thread.start()

    tray_icon = Icon(
        'EmailManager',
        Image.open(ICON_ACTIVE),
        menu=Menu(
            # Labels are callables so a language change (set_language →
            # update_menu) takes effect without restarting the app.
            MenuItem(
                lambda item: t('tray.notifications_on' if _notifications_enabled else 'tray.notifications_off'),
                on_toggle_notifications,
            ),
            MenuItem(lambda item: t('nav.settings'),   on_settings),
            MenuItem(lambda item: t('nav.cleanup'),    on_cleanup),
            MenuItem(lambda item: t('tray.view_log'),  on_view_log),
            Menu.SEPARATOR,
            MenuItem(lambda item: t('action.start'),   on_start),
            MenuItem(lambda item: t('action.restart'), on_restart),
            MenuItem(lambda item: t('action.stop'),    on_stop),
            Menu.SEPARATOR,
            MenuItem(lambda item: t('tray.exit'),      on_exit),
        ),
    )

    if first_run:
        threading.Timer(1.5, lambda: webbrowser.open(f'http://127.0.0.1:{FLASK_PORT}')).start()
    else:
        _start()

    tray_icon.run()
