# C v1.3C — Long Message Delivery

**Class:** VERIFIED BY SOURCE

## Stream consumer overflow split

When `_accumulated > _safe_limit` (~`MAX_MESSAGE_LENGTH - cursor - 100`, TG 4096 → ~3990):

1. Split on last `\n` before limit (or hard cut).  
2. `_send_or_edit(chunk)` **without cursor**.  
3. Reset `_message_id` so next segment is a new message.  
4. Remaining tail stays in `_accumulated`.

On edit failure mid-split: `_fallback_final_send` keeps full accumulated text for fallback send of unsent tail.

## Interaction with finalization defect

Long replies increase:

- number of sequential edits/sends  
- chance of flood `retry_after`  
- wall time in `consumer.run()` after `finish()`  

→ dramatically raise probability of **5s wait_for timeout** canceling drain mid-stream.

## Markdown / Unicode

- Send path: MarkdownV2 with plain fallback (telegram adapter).  
- Stream path uses same adapter send/edit.  
- Failed MD can lengthen retries; still not a root explanation for cursor chrome.

## Duplicate risk after fix

If stream partially delivered then `stream_completed=False`, gateway sends full `final_response` again → user may see overlapping content. Documented trade-off favoring completeness.

## Tests covering long path

- Existing: `test_fallback_final_splits_long_continuation_without_dropping_text`  
- Existing segment / flood tests  
- New: cancel-after-cursor, finish cursor strip, small final delta
