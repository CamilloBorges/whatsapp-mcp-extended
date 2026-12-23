"""WhatsApp MCP Server - stdio transport for Claude Code CLI"""

import json
import os
from pathlib import Path
from typing import Any, Literal

import requests as _requests
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.utilities.types import Image
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

import espelho as _espelho_mod
import numeros as _numeros_mod
from identidade import Identidade as _Identidade
from lib.utils import STORE_PATH as _STORE_PATH
from lib.utils import WHATSAPP_API_BASE_URL as _BRIDGE_URL
from transcribe import AUDIO_EXTS as _AUDIO_EXTS
from transcribe import transcribe_audio as _transcribe_audio

# Phase 2: Group Management
from whatsapp import add_group_members as whatsapp_add_group_members
from whatsapp import create_group as whatsapp_create_group
from whatsapp import create_newsletter as whatsapp_create_newsletter

# Phase 3: Polls
from whatsapp import create_poll as whatsapp_create_poll
from whatsapp import delete_message as whatsapp_delete_message
from whatsapp import demote_admin as whatsapp_demote_admin
from whatsapp import download_media as whatsapp_download_media
from whatsapp import edit_message as whatsapp_edit_message
from whatsapp import follow_newsletter as whatsapp_follow_newsletter
from whatsapp import get_blocklist as whatsapp_get_blocklist
from whatsapp import get_chat as whatsapp_get_chat
from whatsapp import get_contact_by_jid as whatsapp_get_contact_by_jid
from whatsapp import get_contact_by_phone as whatsapp_get_contact_by_phone
from whatsapp import get_contact_chats as whatsapp_get_contact_chats
from whatsapp import get_contact_nickname as whatsapp_get_contact_nickname
from whatsapp import get_direct_chat_by_contact as whatsapp_get_direct_chat_by_contact
from whatsapp import get_group_info as whatsapp_get_group_info
from whatsapp import get_last_interaction as whatsapp_get_last_interaction
from whatsapp import get_message_context as whatsapp_get_message_context
from whatsapp import get_profile_picture as whatsapp_get_profile_picture
from whatsapp import get_setup_qr as whatsapp_get_setup_qr
from whatsapp import get_setup_status as whatsapp_get_setup_status
from whatsapp import leave_group as whatsapp_leave_group
from whatsapp import list_all_contacts as whatsapp_list_all_contacts
from whatsapp import list_chats as whatsapp_list_chats
from whatsapp import list_contact_nicknames as whatsapp_list_contact_nicknames
from whatsapp import list_messages as whatsapp_list_messages
from whatsapp import mark_messages_read as whatsapp_mark_messages_read
from whatsapp import promote_to_admin as whatsapp_promote_to_admin
from whatsapp import remove_contact_nickname as whatsapp_remove_contact_nickname
from whatsapp import remove_group_members as whatsapp_remove_group_members

# Phase 4: History Sync
from whatsapp import request_chat_history as whatsapp_request_chat_history
from whatsapp import search_contacts as whatsapp_search_contacts
from whatsapp import send_audio_message as whatsapp_audio_voice_message
from whatsapp import send_file as whatsapp_send_file
from whatsapp import send_message as whatsapp_send_message
from whatsapp import send_reaction as whatsapp_send_reaction  # Phase 1 features
from whatsapp import set_contact_nickname as whatsapp_set_contact_nickname

# Phase 5: Advanced Features
from whatsapp import set_presence as whatsapp_set_presence
from whatsapp import subscribe_presence as whatsapp_subscribe_presence
from whatsapp import unfollow_newsletter as whatsapp_unfollow_newsletter
from whatsapp import unlink_account as whatsapp_unlink_account
from whatsapp import update_blocklist as whatsapp_update_blocklist
from whatsapp import update_group as whatsapp_update_group

_INLINE_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp"}

# Initialize FastMCP server
#
# Fork-local fix: FastMCP only auto-builds DNS-rebinding-protection settings (allowing Host:
# localhost/127.0.0.1/::1) when constructed with host in that same loopback set. Deployments
# behind a reverse proxy/tunnel run with HOST=0.0.0.0, so that branch never fires, and
# upstream otherwise has no way to allowlist a real public hostname — every request gets
# "421 Invalid Host header" (empty allowed_hosts + protection left on, or a check against
# loopback-only patterns, depending on how it was constructed). Set MCP_TRUSTED_HOSTS
# (comma-separated, e.g. "mcp-whatsapp.example.com") to the Host header your reverse proxy
# actually sends. Unset behaves exactly as upstream (loopback-only, or open if you also pass
# HOST=127.0.0.1).
_trusted_hosts = [h.strip() for h in os.getenv("MCP_TRUSTED_HOSTS", "").split(",") if h.strip()]
_transport_security = (
    TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=_trusted_hosts,
        allowed_origins=[f"https://{h}" for h in _trusted_hosts] + [f"http://{h}" for h in _trusted_hosts],
    )
    if _trusted_hosts
    else None
)

mcp = FastMCP("whatsapp-extended", transport_security=_transport_security)

ALL_TOOLSETS = {
    "core",
    "send",
    "media",
    "history",
    "contacts_write",
    "message_admin",
    "groups",
    "presence",
    "account_admin",
    "newsletter",
    "espelho",
}
DEFAULT_TOOLSETS = set(ALL_TOOLSETS)
ENABLED_TOOLSETS = {
    part.strip().lower()
    for part in os.getenv("WHATSAPP_MCP_TOOLSETS", ",".join(sorted(DEFAULT_TOOLSETS))).split(",")
    if part.strip()
}
if "all" in ENABLED_TOOLSETS:
    ENABLED_TOOLSETS = set(ALL_TOOLSETS)

UNKNOWN_TOOLSETS = ENABLED_TOOLSETS - ALL_TOOLSETS
if UNKNOWN_TOOLSETS:
    raise ValueError(
        f"Unknown WHATSAPP_MCP_TOOLSETS values: {', '.join(sorted(UNKNOWN_TOOLSETS))}. "
        f"Use any of: {', '.join(sorted(ALL_TOOLSETS))}, or all."
    )

ENABLED_TOOLS = {part.strip() for part in os.getenv("WHATSAPP_MCP_TOOLS", "").split(",") if part.strip()}

NicknameAction = Literal["set", "get", "remove", "list"]
GroupAction = Literal["create", "add_members", "remove_members", "promote_admin", "demote_admin", "leave", "update"]
BlocklistAction = Literal["block", "unblock"]
NewsletterAction = Literal["follow", "unfollow", "create"]
PresenceState = Literal["available", "unavailable"]
ChatSort = Literal["last_active", "name"]


def _tool_enabled(name: str, toolset: str) -> bool:
    return toolset in ENABLED_TOOLSETS or name in ENABLED_TOOLS


def tool(
    toolset: str,
    title: str,
    *,
    read_only: bool,
    destructive: bool = False,
    idempotent: bool = False,
    open_world: bool = True,
    description: str | None = None,
) -> Any:
    """Register an MCP tool only when its toolset or explicit name is enabled."""

    def decorator(func: Any) -> Any:
        if not _tool_enabled(func.__name__, toolset):
            return func

        return mcp.tool(
            title=title,
            description=description,
            annotations=ToolAnnotations(
                title=title,
                readOnlyHint=read_only,
                destructiveHint=destructive,
                idempotentHint=idempotent,
                openWorldHint=open_world,
            ),
        )(func)

    return decorator


def _invalid_action(action: str, allowed: tuple[str, ...], replacement: str | None = None) -> dict[str, Any]:
    result: dict[str, Any] = {
        "success": False,
        "error": f"Invalid action '{action}'. Use one of: {', '.join(allowed)}",
        "allowed_actions": list(allowed),
    }
    if replacement:
        result["use_tool"] = replacement
    return result


@tool("core", "Search Contacts", read_only=True, idempotent=True, open_world=False)
def search_contacts(query: str) -> list[dict[str, Any]]:
    """Search WhatsApp contacts by name or phone number.

    Args:
        query: Search term to match against contact names or phone numbers

    Returns:
        List of contact dicts with jid, phone_number, name, first_name, full_name, push_name, business_name, nickname

    Hints:
        - Use returned jid with `list_messages` to filter messages by contact
        - Use `get_contact_context` for detailed contact info, chats, or last interaction
    """
    return whatsapp_search_contacts(query)


@tool("core", "List Messages", read_only=True, idempotent=True, open_world=False)
def list_messages(
    after: str | None = None,
    before: str | None = None,
    chat_jid: str | None = None,
    query: str | None = None,
    limit: int = 20,
    page: int = 0,
    include_context: bool = False,
    context_before: int = 1,
    context_after: int = 1,
) -> list[dict[str, Any]]:
    """Get WhatsApp messages matching specified criteria.

    Args:
        after: Optional ISO-8601 formatted string to only return messages after this date
        before: Optional ISO-8601 formatted string to only return messages before this date
        chat_jid: Optional chat JID to filter messages by chat
        query: Optional search term to filter messages by content
        limit: Maximum number of messages to return (default 20)
        page: Page number for pagination (default 0)
        include_context: Return surrounding messages inline for each result (default False)
        context_before: Messages before each result to include (default 1, requires include_context=True)
        context_after: Messages after each result to include (default 1, requires include_context=True)

    Hints:
        - If expected messages are missing, use `request_history` to sync older messages from phone
        - Set include_context=True to get surrounding messages inline, saving a get_message_context round-trip
        - Use `search_contacts` first to find a contact's JID for filtering
    """
    messages = whatsapp_list_messages(
        after=after,
        before=before,
        sender_phone_number=None,
        chat_jid=chat_jid,
        query=query,
        limit=limit,
        page=page,
        include_context=include_context,
        context_before=context_before,
        context_after=context_after,
    )
    return messages


@tool("core", "List Chats", read_only=True, idempotent=True, open_world=False)
def list_chats(
    query: str | None = None,
    limit: int = 20,
    page: int = 0,
    include_last_message: bool = True,
    sort_by: ChatSort = "last_active",
) -> list[dict[str, Any]]:
    """Get WhatsApp chats matching specified criteria.

    Args:
        query: Optional search term to filter chats by name or JID
        limit: Maximum number of chats to return (default 20)
        page: Page number for pagination (default 0)
        include_last_message: Whether to include the last message in each chat (default True)
        sort_by: Field to sort results by, either "last_active" or "name" (default "last_active")

    Hints:
        - Use returned jid with `list_messages` to get all messages in a specific chat
        - Use `get_chat` for detailed metadata of a specific chat by JID
        - For group chats (jid ends with @g.us), use `get_group_info` for participant list
    """
    chats = whatsapp_list_chats(
        query=query, limit=limit, page=page, include_last_message=include_last_message, sort_by=sort_by
    )
    return chats


@tool("core", "Get Chat", read_only=True, idempotent=True, open_world=False)
def get_chat(chat_jid: str, include_last_message: bool = True) -> dict[str, Any]:
    """Get WhatsApp chat metadata by JID.

    Args:
        chat_jid: The JID of the chat to retrieve
        include_last_message: Whether to include the last message (default True)
    """
    chat = whatsapp_get_chat(chat_jid, include_last_message)
    return chat


@tool("core", "Get Message Context", read_only=True, idempotent=True, open_world=False)
def get_message_context(message_id: str, before: int = 5, after: int = 5) -> dict[str, Any]:
    """Get context around a specific WhatsApp message.

    Args:
        message_id: The ID of the message to get context for
        before: Number of messages to include before the target message (default 5)
        after: Number of messages to include after the target message (default 5)

    Hints:
        - Get message_id from `list_messages` results first
        - Use for understanding conversation flow around a specific message
        - Useful after finding a message via search to see full context
    """
    context = whatsapp_get_message_context(message_id, before, after)
    return context


@tool("send", "Send Message", read_only=False)
def send_message(recipient: str, message: str, mentioned_jids: list[str] | None = None) -> dict[str, Any]:
    """Send a WhatsApp message to a person or group. For group chats use the JID.

    Args:
        recipient: The recipient - either a phone number with country code but no + or other symbols,
                 or a JID (e.g., "123456789@s.whatsapp.net" or a group JID like "123456789@g.us")
        message: The message text to send
        mentioned_jids: Optional list of JIDs to mention in the message (e.g. ["123456789@s.whatsapp.net"])

    Returns:
        A dictionary containing success status and a status message
    """
    return whatsapp_send_message(recipient, message, mentioned_jids)


@tool("media", "Send File", read_only=False)
def send_file(
    recipient: str,
    media_path: str | None = None,
    file_content_base64: str | None = None,
    filename: str | None = None,
) -> dict[str, Any]:
    """Send a file such as a picture, raw audio, video or document via WhatsApp to the specified recipient. For group messages use the JID.

    Provide the file either as a path on the server, or inline as base64.

    Args:
        recipient: The recipient - either a phone number with country code but no + or other symbols,
                 or a JID (e.g., "123456789@s.whatsapp.net" or a group JID like "123456789@g.us")
        media_path: The absolute path to the media file to send (image, video, document).
                 This is a path on the *server*, so it only works for files already there.
        file_content_base64: The file's bytes, base64-encoded. Use this for a local file —
                 the server cannot read your filesystem. Requires filename.
        filename: Name for the file, including extension (e.g. "screenshot.png"). Required
                 with file_content_base64; the extension determines how WhatsApp shows it.

    Returns:
        A dictionary containing success status and a status message

    Hints:
        - Exactly one of media_path or file_content_base64 is required
        - To send an image you just created locally, base64-encode it and pass
          file_content_base64 with a filename
    """
    return whatsapp_send_file(recipient, media_path, file_content_base64, filename)


@tool("media", "Send Audio Message", read_only=False)
def send_audio_message(recipient: str, media_path: str) -> dict[str, Any]:
    """Send any audio file as a WhatsApp audio message to the specified recipient. For group messages use the JID. If it errors due to ffmpeg not being installed, use send_file instead.

    Args:
        recipient: The recipient - either a phone number with country code but no + or other symbols,
                 or a JID (e.g., "123456789@s.whatsapp.net" or a group JID like "123456789@g.us")
        media_path: The absolute path to the audio file to send (will be converted to Opus .ogg if it's not a .ogg file)

    Returns:
        A dictionary containing success status and a status message
    """
    return whatsapp_audio_voice_message(recipient, media_path)


def _local_media_path(bridge_path: str) -> str:
    """Map a bridge-relative media path ("store/...") to this container's store mount."""
    if os.path.isabs(bridge_path) or os.path.exists(bridge_path):
        return bridge_path
    rel = Path(bridge_path)
    if rel.parts and rel.parts[0] == "store":
        candidate = Path(_STORE_PATH, *rel.parts[1:])
        if candidate.exists():
            return str(candidate)
    return bridge_path


@tool("media", "Download Media", read_only=True, idempotent=True, open_world=False)
def download_media(message_id: str, chat_jid: str) -> Any:
    """Download media from a WhatsApp message and get the local file path.

    For image media (jpg/jpeg/png/gif/webp) the response also embeds the image
    inline as an MCP image content block, so MCP clients without filesystem
    access can still view and analyze it without a separate Read step.

    For audio media (ogg/opus/m4a/mp3/wav/aac/amr) the response includes a
    speech-to-text transcript from the whisper-mcp service (see `transcript` / `transcript_error`
    below) — WhatsApp's own in-app transcription is device-local and never
    reaches this API, so this is the only way an MCP client gets the text.

    Args:
        message_id: The ID of the message containing the media
        chat_jid: The JID of the chat containing the message

    Returns:
        For images: a list with [inline image, status dict].
        For audio: a status dict with success, message, file_path, and either
            transcript (+ transcript_language) or transcript_error.
        For other media: a status dict with success, message, file_path.

    Hints:
        - Use `list_messages` first to find messages with media_type set (image, video, audio, document)
        - The message_id and chat_jid come from `list_messages` results
        - Check message has media_type before attempting download
    """
    file_path = whatsapp_download_media(message_id, chat_jid)

    if not file_path:
        return {"success": False, "message": "Failed to download media"}

    status = {
        "success": True,
        "message": "Media downloaded successfully",
        "file_path": file_path,
    }

    # The bridge answers with a path relative to *its own* working dir
    # ("store/media/..."); here the same volume is mounted at _STORE_PATH.
    local_path = _local_media_path(file_path)
    suffix = Path(file_path).suffix.lower()

    if suffix in _INLINE_IMAGE_EXTS:
        return [Image(path=local_path), status]

    if suffix in _AUDIO_EXTS:
        result = _transcribe_audio(local_path)
        if "text" in result:
            status["transcript"] = result["text"]
            status["transcript_language"] = result.get("language")
        else:
            status["transcript_error"] = result.get("error", "unknown error")

    return status


@tool("account_admin", "Get Setup QR", read_only=True)
def get_setup_qr() -> Any:
    """Get the WhatsApp linking QR code to connect this account.

    Call this when the account is not yet linked (see `setup_status`). Scan the
    returned QR code from WhatsApp on your phone: Settings > Linked Devices >
    Link a Device. The QR rotates periodically — call again for a fresh one.

    Returns:
        If linking is needed: a list with [QR image, status dict].
        If already linked: a status dict with needs_pairing=False.
    """
    result = whatsapp_get_setup_qr()
    if "error" in result:
        return {"success": False, "error": result["error"]}

    if not result.get("needs_pairing") or not result.get("qr"):
        return {"success": True, "needs_pairing": False, "message": "Account already linked."}

    import io

    import qrcode

    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=10, border=4)
    qr.add_data(result["qr"])
    qr.make(fit=True)
    buf = io.BytesIO()
    qr.make_image(fill_color="black", back_color="white").save(buf, format="PNG")
    status = {
        "success": True,
        "needs_pairing": True,
        "message": "Scan this QR in WhatsApp > Linked Devices > Link a Device. It rotates; call again for a fresh code.",
    }
    return [Image(data=buf.getvalue(), format="png"), status]


@tool("account_admin", "Setup Status", read_only=True, idempotent=True, open_world=False)
def setup_status() -> dict[str, Any]:
    """Check whether this WhatsApp account is linked and connected.

    Returns:
        A dict with `needs_pairing` (True if a QR scan is required via
        `get_setup_qr`), `connected`, and other bridge sync-status fields.
    """
    return whatsapp_get_setup_status()


@tool("account_admin", "Unlink Account", read_only=False, destructive=True)
def unlink() -> dict[str, Any]:
    """Log out and unlink this WhatsApp account, wiping the local session.

    After unlinking, the account is disconnected and a new QR scan via
    `get_setup_qr` is required to use it again. Use with care.

    Returns:
        A dict with success status.
    """
    return whatsapp_unlink_account()


@tool("core", "List All Contacts", read_only=True, idempotent=True, open_world=False)
def list_all_contacts(limit: int = 100) -> list[dict[str, Any]]:
    """List all WhatsApp contacts with their information.

    Args:
        limit: Maximum number of contacts to return (default 100)

    Returns:
        List of contact dicts with jid, phone_number, name, first_name, full_name, push_name, business_name, nickname
    """
    return whatsapp_list_all_contacts(limit)


@tool(
    "core",
    "Get Contact Context",
    read_only=True,
    idempotent=True,
    open_world=False,
    description=(
        "Get contact details plus optional related chats and last interaction. "
        "Use after search_contacts when you need more context for a person."
    ),
)
def get_contact_context(
    identifier: str,
    include_chats: bool = False,
    include_last_interaction: bool = False,
    limit: int = 20,
    page: int = 0,
) -> dict[str, Any]:
    """Get contact details and optional chat/message context in one composable call."""
    contact = whatsapp_get_contact_by_jid(identifier)
    if not contact:
        contact = whatsapp_get_contact_by_phone(identifier)

    jid = contact.get("jid") if contact else identifier
    result: dict[str, Any] = {"contact": contact}

    if include_chats:
        result["chats"] = whatsapp_get_contact_chats(jid, limit, page)
        result["direct_chat"] = whatsapp_get_direct_chat_by_contact(jid.split("@")[0])
    if include_last_interaction:
        result["last_interaction"] = whatsapp_get_last_interaction(jid)

    return result


@tool("core", "Get Direct Chat By Contact", read_only=True, idempotent=True, open_world=False)
def get_direct_chat_by_contact(phone_number: str) -> dict[str, Any] | None:
    """Find the direct message chat for a phone number.

    Args:
        phone_number: Phone number to look up — digits only, partial match supported (e.g. "60123456789")

    Returns:
        Chat dict with jid, name, last_message_time, last_message — or null if no DM found

    Hints:
        - Faster than get_contact_context when you only need the chat JID
        - Returns only DM chats (not groups)
        - Use returned jid with list_messages to read the conversation
    """
    return whatsapp_get_direct_chat_by_contact(phone_number)


@tool(
    "contacts_write",
    "Manage Nickname",
    read_only=False,
    description=(
        "Manage custom contact nicknames. "
        "Use action='set', 'get', 'remove', or 'list'. This changes only local nickname metadata."
    ),
)
def manage_nickname(action: NicknameAction, jid: str | None = None, nickname: str | None = None) -> dict[str, Any]:
    """Manage custom contact nicknames with one action-based tool."""
    allowed = ("set", "get", "remove", "list")
    if action not in allowed:
        return _invalid_action(action, allowed, "manage_nickname")

    if action == "list":
        return {"success": True, "nicknames": whatsapp_list_contact_nicknames()}
    if not jid:
        return {"success": False, "error": "jid is required for set/get/remove", "use_tool": "manage_nickname"}
    if action == "set":
        if nickname is None:
            return {"success": False, "error": "nickname is required for action='set'", "use_tool": "manage_nickname"}
        return whatsapp_set_contact_nickname(jid, nickname)
    if action == "get":
        return {"success": True, "jid": jid, "nickname": whatsapp_get_contact_nickname(jid)}
    return whatsapp_remove_contact_nickname(jid)


# Phase 1 Features: Reactions, Edit, Delete, Group Info, Mark Read


@tool("send", "Send Reaction", read_only=False)
def send_reaction(chat_jid: str, message_id: str, emoji: str) -> dict[str, Any]:
    """Send an emoji reaction to a WhatsApp message.

    Args:
        chat_jid: The JID of the chat containing the message
        message_id: The ID of the message to react to
        emoji: The emoji to react with (empty string to remove reaction)

    Returns:
        A dictionary containing success status, chat_jid, message_id, emoji, and action
    """
    return whatsapp_send_reaction(chat_jid, message_id, emoji)


@tool("message_admin", "Edit Message", read_only=False)
def edit_message(chat_jid: str, message_id: str, new_content: str) -> dict[str, Any]:
    """Edit a previously sent WhatsApp message.

    Args:
        chat_jid: The JID of the chat containing the message
        message_id: The ID of the message to edit
        new_content: The new message content

    Returns:
        A dictionary containing success status, chat_jid, message_id, and new_content
    """
    return whatsapp_edit_message(chat_jid, message_id, new_content)


@tool("message_admin", "Delete Message", read_only=False, destructive=True)
def delete_message(chat_jid: str, message_id: str, sender_jid: str | None = None) -> dict[str, Any]:
    """Delete/revoke a WhatsApp message.

    Args:
        chat_jid: The JID of the chat containing the message
        message_id: The ID of the message to delete
        sender_jid: Optional sender JID for admin revoking others' messages in groups

    Returns:
        A dictionary containing success status, chat_jid, and message_id
    """
    return whatsapp_delete_message(chat_jid, message_id, sender_jid)


@tool("core", "Get Group Info", read_only=True, idempotent=True, open_world=False)
def get_group_info(group_jid: str) -> dict[str, Any]:
    """Get information about a WhatsApp group.

    Args:
        group_jid: The JID of the group (e.g., "123456789@g.us")

    Returns:
        A dictionary containing success, group_jid, name, topic, participant_count, participants
    """
    return whatsapp_get_group_info(group_jid)


@tool("message_admin", "Mark Read", read_only=False)
def mark_read(chat_jid: str, message_ids: list[str], sender_jid: str | None = None) -> dict[str, Any]:
    """Mark WhatsApp messages as read (sends blue ticks).

    Args:
        chat_jid: The JID of the chat containing the messages
        message_ids: List of message IDs to mark as read
        sender_jid: Optional sender JID (required for group chats)

    Returns:
        A dictionary containing success status, chat_jid, message_ids, and count
    """
    return whatsapp_mark_messages_read(chat_jid, message_ids, sender_jid)


# Phase 2: Group Management


@tool(
    "groups",
    "Manage Group",
    read_only=False,
    destructive=True,
    description=(
        "Manage WhatsApp groups with one composable tool. "
        "Use action='create', 'add_members', 'remove_members', 'promote_admin', 'demote_admin', 'leave', or 'update'. "
        "Requires group admin rights for most actions."
    ),
)
def manage_group(
    action: GroupAction,
    group_jid: str | None = None,
    name: str | None = None,
    participants: list[str] | None = None,
    participant: str | None = None,
    topic: str | None = None,
) -> dict[str, Any]:
    """Create/update/administer groups through one action-based tool."""
    allowed = ("create", "add_members", "remove_members", "promote_admin", "demote_admin", "leave", "update")
    if action not in allowed:
        return _invalid_action(action, allowed, "manage_group")

    if action == "create":
        if not name or not participants:
            return {
                "success": False,
                "error": "name and participants are required for action='create'",
                "use_tool": "manage_group",
            }
        return whatsapp_create_group(name, participants)

    if not group_jid:
        return {"success": False, "error": "group_jid is required for this action", "use_tool": "manage_group"}
    if action == "add_members":
        if not participants:
            return {
                "success": False,
                "error": "participants is required for action='add_members'",
                "use_tool": "manage_group",
            }
        return whatsapp_add_group_members(group_jid, participants)
    if action == "remove_members":
        if not participants:
            return {
                "success": False,
                "error": "participants is required for action='remove_members'",
                "use_tool": "manage_group",
            }
        return whatsapp_remove_group_members(group_jid, participants)
    if action == "promote_admin":
        if not participant:
            return {
                "success": False,
                "error": "participant is required for action='promote_admin'",
                "use_tool": "manage_group",
            }
        return whatsapp_promote_to_admin(group_jid, participant)
    if action == "demote_admin":
        if not participant:
            return {
                "success": False,
                "error": "participant is required for action='demote_admin'",
                "use_tool": "manage_group",
            }
        return whatsapp_demote_admin(group_jid, participant)
    if action == "leave":
        return whatsapp_leave_group(group_jid)
    return whatsapp_update_group(group_jid, name, topic)


# Phase 3: Polls


@tool("send", "Create Poll", read_only=False)
def create_poll(chat_jid: str, question: str, options: list[str], multi_select: bool = False) -> dict[str, Any]:
    """Create and send a poll to a WhatsApp chat.

    Args:
        chat_jid: The JID of the chat to send the poll to
        question: The poll question
        options: List of poll options (2-12 options required)
        multi_select: If True, allows multiple selections; if False, single selection only (default: False)

    Returns:
        A dictionary containing success, message_id, timestamp, chat_jid, question, options
    """
    return whatsapp_create_poll(chat_jid, question, options, multi_select)


# Phase 4: History Sync


@tool("history", "Request History", read_only=False)
def request_history(
    chat_jid: str, oldest_msg_id: str, oldest_msg_timestamp: int, oldest_msg_from_me: bool = False, count: int = 50
) -> dict[str, Any]:
    """Request older messages for a chat (on-demand history sync).

    This requests WhatsApp to sync older messages for a specific chat.
    The messages will appear in the database after the sync completes.
    Note: Only works if the phone has older messages available.

    Args:
        chat_jid: The JID of the chat to request history for
        oldest_msg_id: The ID of the oldest message currently in the chat
        oldest_msg_timestamp: Unix timestamp in milliseconds of the oldest message
        oldest_msg_from_me: Whether the oldest message was sent by you (default: False)
        count: Number of messages to request (max 50, default: 50)

    Returns:
        A dictionary containing success status and message

    Hints:
        - Use `list_messages` first to get the oldest_msg_id and oldest_msg_timestamp
        - After requesting, wait a few seconds then use `list_messages` to see synced messages
        - Use when `list_messages` returns fewer messages than expected
    """
    return whatsapp_request_chat_history(chat_jid, oldest_msg_id, oldest_msg_timestamp, oldest_msg_from_me, count)


# Phase 5: Advanced Features


@tool("presence", "Set Presence", read_only=False)
def set_presence(presence: PresenceState) -> dict[str, Any]:
    """Set your own presence status (available/unavailable).

    Args:
        presence: Either "available" or "unavailable"

    Returns:
        A dictionary containing success status and presence
    """
    return whatsapp_set_presence(presence)


@tool("presence", "Subscribe Presence", read_only=False)
def subscribe_presence(jid: str) -> dict[str, Any]:
    """Subscribe to presence updates for a contact.

    After subscribing, you'll receive presence events for this contact.
    Note: Presence events arrive asynchronously via event handlers.

    Args:
        jid: The JID of the contact to subscribe to (e.g., "123456789@s.whatsapp.net")

    Returns:
        A dictionary containing success status
    """
    return whatsapp_subscribe_presence(jid)


@tool("core", "Get Profile Picture", read_only=True, idempotent=True, open_world=False)
def get_profile_picture(jid: str, preview: bool = False) -> dict[str, Any]:
    """Get the profile picture URL for a user or group.

    Args:
        jid: The JID of the user or group
        preview: If True, get thumbnail instead of full resolution (default: False)

    Returns:
        A dictionary with url, id, type, direct_path (or has_picture=False if none)
    """
    return whatsapp_get_profile_picture(jid, preview)


@tool("account_admin", "Get Blocklist", read_only=True, idempotent=True, open_world=False)
def get_blocklist() -> dict[str, Any]:
    """Get the list of blocked WhatsApp users.

    Returns:
        A dictionary with users list and count
    """
    return whatsapp_get_blocklist()


@tool(
    "account_admin",
    "Manage Blocklist",
    read_only=False,
    destructive=True,
    description=("Block or unblock WhatsApp users. Use get_blocklist for read-only listing."),
)
def manage_blocklist(action: BlocklistAction, jid: str) -> dict[str, Any]:
    """Block or unblock users through one action-based tool."""
    allowed = ("block", "unblock")
    if action not in allowed:
        return _invalid_action(action, allowed, "manage_blocklist")
    if not jid:
        return {"success": False, "error": "jid is required for block/unblock", "use_tool": "manage_blocklist"}
    return whatsapp_update_blocklist(jid, action)


@tool(
    "newsletter",
    "Manage Newsletter",
    read_only=False,
    destructive=True,
    description=("Follow, unfollow, or create WhatsApp newsletters/channels."),
)
def manage_newsletter(
    action: NewsletterAction,
    jid: str | None = None,
    name: str | None = None,
    description: str = "",
) -> dict[str, Any]:
    """Follow, unfollow, or create newsletters through one action-based tool."""
    allowed = ("follow", "unfollow", "create")
    if action not in allowed:
        return _invalid_action(action, allowed, "manage_newsletter")
    if action == "create":
        if not name:
            return {"success": False, "error": "name is required for action='create'", "use_tool": "manage_newsletter"}
        return whatsapp_create_newsletter(name, description)
    if not jid:
        return {"success": False, "error": "jid is required for follow/unfollow", "use_tool": "manage_newsletter"}
    if action == "follow":
        return whatsapp_follow_newsletter(jid)
    return whatsapp_unfollow_newsletter(jid)


def _bridge_get(path: str) -> dict[str, Any]:
    api_key = os.getenv("API_KEY") or os.getenv("WHATSAPP_API_KEY")
    headers = {"X-API-Key": api_key} if api_key else {}
    try:
        r = _requests.get(f"{_BRIDGE_URL}{path}", headers=headers, timeout=5)
        r.raise_for_status()
        return r.json()
    except Exception as exc:
        return {"error": str(exc)}


# Fork-local (fase 3 do espelho e vagas de número): consultas ao Postgres do espelho, com os áudios
# já transcritos e sem passar pela ponte, e os números em vagas. Toolset "espelho"; ver espelho.py,
# numeros.py e identidade.py. Cada conta só é usada pelo dono (quem a adicionou).

_identidade_cache: list[Any] = []


def _quem() -> str | None:
    """A pessoa que chama, pelo JWT do Access (via Hub ou acesso direto); None se não der para saber."""
    if not _identidade_cache:
        _identidade_cache.append(_Identidade.do_ambiente())
    try:
        cabecalhos = getattr(mcp.get_context().request_context.request, "headers", None)
    except (LookupError, ValueError, AttributeError):
        return None
    return _identidade_cache[0].pessoa(cabecalhos)


def _no_espelho(funcao: Any, **argumentos: Any) -> dict[str, Any]:
    try:
        return funcao(_quem(), **argumentos)
    except _espelho_mod.ErroEspelho as e:
        return {"success": False, "error": str(e)}


@tool("espelho", "Resumo do período (espelho)", read_only=True, idempotent=True, open_world=False)
def resumo_do_periodo(
    inicio: str,
    fim: str | None = None,
    conta: str | None = None,
    classificacoes: list[str] | None = None,
    chat: str | None = None,
) -> dict[str, Any]:
    """Conversas do WhatsApp num período, prontas para ler: uma linha por mensagem, por chat, com os
    áudios já transcritos. Use no lugar de list_chats + list_messages para "o que aconteceu ontem/hoje".

    Args:
        inicio: Data (AAAA-MM-DD, o dia inteiro) ou data e hora (AAAA-MM-DDTHH:MM), hora de Porto Alegre
        fim: Opcional. Data (inclui o dia) ou data e hora (exclusiva). Sem fim: um dia a partir do início
        conta: Opcional. Qual dos seus números (status_do_numero lista); padrão: o primeiro
        classificacoes: Quais chats entram: trabalho, pessoal, treinamento, ruido, a_classificar
            (padrão: trabalho, pessoal e a_classificar). Treinamento (cursos e aulas) só quando a
            pessoa pedir; ele também entra se você informar o chat
        chat: Opcional. Nome (parte dele) ou JID de um chat só

    Returns:
        chats (com as linhas "HH:MM Quem: texto"), total_mensagens, audios_sem_transcricao e truncado.
        Se truncado, os chats que não couberam vêm em chats_sem_detalhe: peça um de cada vez.
    """
    return _no_espelho(
        _espelho_mod.resumo_do_periodo, inicio=inicio, fim=fim, conta=conta, classificacoes=classificacoes, chat=chat
    )


@tool("espelho", "Buscar no espelho", read_only=True, idempotent=True, open_world=False)
def buscar_no_espelho(
    texto: str,
    conta: str | None = None,
    desde: str | None = None,
    ate: str | None = None,
    chat: str | None = None,
    limite: int = 20,
    contexto: int = 2,
    classificacoes: list[str] | None = None,
) -> dict[str, Any]:
    """Busca em português nas mensagens e nas transcrições dos áudios, devolvendo cada achado com as
    mensagens vizinhas (a mensagem encontrada vem marcada com »). Os grupos de treinamento (cursos e
    aulas) ficam de fora: para pesquisar neles, quando a pessoa pedir, use classificacoes=["treinamento"].

    Args:
        texto: O que buscar. Aceita a sintaxe de busca web: "frase exata", -excluir, palavra OR outra
        conta: Opcional. Qual dos seus números; padrão: o primeiro
        desde: Opcional. Data (AAAA-MM-DD) ou data e hora inicial
        ate: Opcional. Data final (inclui o dia)
        chat: Opcional. Nome (parte dele) ou JID de um chat só
        limite: Máximo de achados, mais recentes primeiro (até 50)
        contexto: Mensagens antes e depois de cada achado (até 10)
        classificacoes: Opcional. Quais chats entram: trabalho, pessoal, treinamento, ruido,
            a_classificar (padrão: todos menos treinamento, que também entra se você informar o chat)
    """
    return _no_espelho(
        _espelho_mod.buscar,
        texto=texto,
        conta=conta,
        desde=desde,
        ate=ate,
        chat=chat,
        limite=limite,
        contexto=contexto,
        classificacoes=classificacoes,
    )


@tool("espelho", "Consultar o espelho (SQL)", read_only=True, idempotent=True, open_world=False)
def consultar_espelho(sql: str, conta: str | None = None, limite: int = 200) -> dict[str, Any]:
    """SQL só de leitura no espelho, para o que as outras ferramentas não cobrem (contagens, listas de
    chats, quem mais falou...). Uma consulta SELECT/WITH por vez, no fuso de Porto Alegre, só nas
    tabelas da sua conta.

    Tabelas: chats (jid, nome, tipo, classificacao, motivo, ultima_mensagem), mensagens (chat_jid, id,
    remetente, remetente_nome, enviada_por_mim, momento, texto, tipo_midia, arquivo, resposta_a, busca
    tsvector), transcricoes (chat_jid, id, texto, busca), midias (chat_jid, id, tipo, chave_r2, tamanho),
    fila (status da fila de mídias). Em buscas de conteúdo, deixe de fora os chats com classificacao
    'treinamento', salvo se a pessoa pedir.

    Args:
        sql: A consulta
        conta: Opcional. Qual dos seus números; padrão: o primeiro
        limite: Máximo de linhas (até 500)
    """
    return _no_espelho(_espelho_mod.consultar, sql=sql, conta=conta, limite=limite)


@tool("espelho", "Adicionar número do WhatsApp", read_only=False, idempotent=False, open_world=True)
def adicionar_numero(telefone: str, conta: str) -> dict[str, Any]:
    """Conecta um número de WhatsApp ao espelho numa vaga livre e devolve o código de pareamento de
    8 caracteres (sem QR). A pessoa digita o código no celular desse número, em Aparelhos conectados →
    Conectar aparelho → Conectar com número de telefone. O número fica só para quem o adicionou.

    Args:
        telefone: O número completo com DDI e DDD, ex.: +55 51 99999-9999
        conta: Um nome curto para a conta, em minúsculas (ex.: ana, armazem)

    Returns:
        codigo (ex.: K7QX-29MD), expira_em_segundos e as instrucoes para passar à pessoa.
        Mostre o código e as instruções; depois confira com status_do_numero.
    """
    return _no_espelho(_numeros_mod.adicionar, telefone=telefone, conta=conta)


@tool("espelho", "Status dos meus números do WhatsApp", read_only=True, idempotent=True, open_world=True)
def status_do_numero(conta: str | None = None) -> dict[str, Any]:
    """Os seus números de WhatsApp no espelho: se a ponte está pareada e conectada, se há código de
    pareamento pendente, quantas mensagens já foram copiadas e a última. Também diz quantas vagas
    estão livres.

    Args:
        conta: Opcional. Uma conta só; sem ela, todas as suas
    """
    return _no_espelho(_numeros_mod.status, conta=conta)


@tool("espelho", "Remover número do WhatsApp", read_only=False, destructive=True, open_world=True)
def remover_numero(conta: str, confirmar: bool = False) -> dict[str, Any]:
    """Desconecta um dos seus números do servidor (como 'Sair' em Aparelhos conectados). O histórico
    já copiado continua no espelho, só para você, e a vaga continua sua para reconectar depois.

    Args:
        conta: Qual dos seus números
        confirmar: Precisa ser true para desconectar; sem isso, só explica o que vai acontecer
    """
    return _no_espelho(_numeros_mod.remover, conta=conta, confirmar=confirmar)


@tool("espelho", "Classificar chats do WhatsApp", read_only=False, idempotent=True, open_world=False)
def classificar_chat(
    chats: list[str], classificacao: str, conta: str | None = None, motivo: str | None = None
) -> dict[str, Any]:
    """Classifica chats de um dos seus números. A classificação decide o que o espelho guarda:
    trabalho e pessoal: texto, mídias e áudios transcritos; treinamento (cursos, aulas, instrução):
    guarda o mesmo, mas fica fora do resumo_do_periodo e do buscar_no_espelho, salvo se pedido;
    ruido: só o texto (e fica fora do resumo_do_periodo); ignorar: as mensagens novas
    deixam de entrar; a_classificar: volta ao início.
    Para escolher, liste os chats com consultar_espelho (SELECT jid, nome, classificacao,
    ultima_mensagem FROM chats ORDER BY ultima_mensagem DESC). Sugira em lote e peça a confirmação
    da pessoa antes de classificar.

    Args:
        chats: JIDs ou nomes exatos dos chats (até 200)
        classificacao: trabalho, pessoal, treinamento, ruido, ignorar ou a_classificar
        conta: Opcional. Qual dos seus números; padrão: o primeiro
        motivo: Opcional. Por que (fica registrado no chat)
    """
    return _no_espelho(_espelho_mod.classificar, chats=chats, classificacao=classificacao, conta=conta, motivo=motivo)


@tool("espelho", "Mídia de uma mensagem (espelho)", read_only=False, idempotent=True, open_world=True)
def midia_da_mensagem(chat_jid: str, message_id: str, conta: str | None = None) -> Any:
    """Busca a mídia de uma mensagem na ponte do seu número: foto (vem na resposta), áudio
    (transcrito e guardado no espelho) ou documento/vídeo (caminho do arquivo). Use quando o
    resumo_do_periodo mostrar só a etiqueta ([áudio], [foto]) sem o conteúdo. Se o servidor do
    WhatsApp já apagou a mídia, a ponte pede ao celular que reenvie: o celular precisa estar ligado
    e ainda ter o arquivo (pode levar até ~45 s).

    Args:
        chat_jid: JID do chat (vem no buscar_no_espelho ou no consultar_espelho)
        message_id: ID da mensagem
        conta: Opcional. Qual dos seus números; padrão: o primeiro
    """
    resultado = _no_espelho(
        _numeros_mod.midia, chat_jid=chat_jid, message_id=message_id, conta=conta, transcrever=_transcribe_audio
    )
    arquivo = resultado.get("arquivo") if isinstance(resultado, dict) else None
    if arquivo and Path(arquivo).suffix.lower() in _INLINE_IMAGE_EXTS and Path(arquivo).exists():
        return [Image(path=arquivo), resultado]
    return resultado


@mcp.resource("whatsapp://status")
def resource_status() -> str:
    """Live bridge connection state — connected, needs_pairing, disconnected_for."""
    data = _bridge_get("/connection")
    return json.dumps(data)


@mcp.resource("whatsapp://sync-status")
def resource_sync_status() -> str:
    """Bridge sync statistics — message/chat counts, DB size, last sync time."""
    data = _bridge_get("/sync-status")
    return json.dumps(data)


if __name__ == "__main__":
    transport = os.getenv("MCP_TRANSPORT", "stdio")
    if transport in {"sse", "streamable-http"}:
        mcp.settings.host = os.getenv("HOST", "0.0.0.0")
        mcp.settings.port = int(os.getenv("PORT", "8081"))
    mcp.run(transport=transport)
