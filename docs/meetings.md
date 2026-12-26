# Meetings

The **Meetings** page (both apps) turns a recording or a transcript into a summary, the decisions, action items with who and when,
and the open questions. Code: `bot/meetings`, routes: `/api/meetings` (`bot/dashboard/meetings_api.py`, the owner's token only).

- **Transcripts** (`.txt`, `.md`, `.vtt`, `.srt`, or pasted) need nothing else. Times and speaker names in a caption file are kept.
- **Recordings** (audio or video) need ffmpeg and the speech-to-text engine from the ABP Agents page (Voice & chat apps). The page says
  whether the sound leaves this computer. A recording is cut into five-minute parts; what was heard is kept after each part, so
  **Try again** goes on where it stopped.
- **The model.** Blank means the best local model. Another one (`provider/model`) gets the whole transcript; privacy mode refuses any
  that does not run on this computer.
- **Check this.** The model must copy the words each decision and action item is based on. When they are not in the transcript, the item is
  marked. A quote that is there shows the words were said, not that the model understood them.
- **Agents** can read meetings (`meeting_notes`) only when "Agents may read meetings" is on; it is off by default. The transcript goes to
  the model as text to read, and that model has no tools.
- **Kept** in `data/agent/meetings`: one JSON file per meeting (part of the state backup) and the recordings in `audio/` (not part of it;
  switch off "Keep recordings" to delete each one after its notes are written).

One meeting is worked on at a time. ABP does not join calls or record anything itself.
Tested with a stand-in model and speech engine and real ffmpeg; not yet with a real Whisper service.
