import asyncio
import os
import tempfile


class VoiceTranscribeError(Exception):
    pass


async def save_and_transcribe(message, bot, llm, with_language: bool = False):
    """
    Transcribe a voice message and return the transcript text.

    Callers that also need Whisper's detected language (e.g. the grammar
    feedback language guard) pass with_language=True and get
    (transcript_text, detected_language_code) instead, where the language is
    the ISO-639-1 code from Whisper (e.g. "en", "bg") or None if unavailable.
    The default keeps every existing caller working unchanged.
    """
    if getattr(message, "voice", None) is None:
        raise VoiceTranscribeError("no voice in message")
    fd, path = tempfile.mkstemp(suffix=".ogg")
    os.close(fd)
    try:
        await bot.download(message.voice, destination=path)
        if hasattr(llm, "transcribe_async"):
            result = await llm.transcribe_async(path)
        else:
            result = await asyncio.to_thread(llm.transcribe, path)

        # Groq SDK 1.7.0 returns dict with .text and .language when response_format
        # is not overridden (default "json"), or a plain string in some configurations.
        if isinstance(result, dict):
            transcript = result.get("text", result.get("text", ""))
            language = result.get("language")
        else:
            # Fallback: SDK returned a string or unexpected type
            transcript = str(result) if result else ""
            language = None

        if with_language:
            return transcript, language
        return transcript
    finally:
        if os.path.exists(path):
            os.remove(path)
