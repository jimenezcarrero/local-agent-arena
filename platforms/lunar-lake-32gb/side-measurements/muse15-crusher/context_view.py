"""Rebuild one private Pi 1.10.0 request view from its pre-response session boundary.

Run only against a private session file. Output includes private message text.
"""
import argparse
import json


SUMMARY_PREFIX = (
    "The conversation history before this point was compacted into the following summary:\n\n<summary>\n"
)
REASONING_FIELDS = ("reasoning_content", "reasoning", "reasoning_text")


class UnknownContext(ValueError):
    pass


def text(content):
    if isinstance(content,str):
        return content
    if not isinstance(content,list):
        raise UnknownContext("unexpected message content")
    if any(b["type"] not in ("text","thinking","toolCall") for b in content):
        raise UnknownContext("unsupported content block")
    return "".join(b["text"] for b in content if b["type"]=="text")


def system_text(message):
    parts=[text(message.get("content","")), *message.get("sections",{}).values()]
    if any(v is not None and not isinstance(v,str) for v in parts):
        raise UnknownContext("unrecognized system prompt sections")
    return "\n\n".join(v for v in parts if v)


def at_response(entries, response_id):
    """Return audit sources and the corresponding text projection, or fail closed."""
    messages = []
    path = []
    user_one = None
    by_id = {}
    parent = None
    for entry in entries:
        if entry["type"]=="session":
            continue
        if entry.get("parentId")!=parent or not entry.get("id") or entry["id"] in by_id:
            raise UnknownContext("nonlinear or damaged session")
        if entry["id"]==response_id:
            if entry.get("message",{}).get("role")!="assistant":
                raise UnknownContext("boundary is not an assistant response")
            break
        parent=entry["id"]
        by_id[parent]=len(path)
        path.append(entry)
        if user_one is None and entry.get("message",{}).get("role")=="user":
            user_one=parent
    else:
        raise UnknownContext("response boundary not found")
    allowed = {"message", "compaction", "model_change", "thinking_level_change", "session_info"}
    if any(e["type"] not in allowed for e in path):
        raise UnknownContext("projection has a context edit or nonstandard entry")
    latest = next((i for i in range(len(path)-1,-1,-1) if path[i]["type"]=="compaction"),None)
    if latest is not None:
        compact=path[latest]
        start=by_id.get(compact.get("firstKeptEntryId"))
        if start is None or start>latest:
            raise UnknownContext("unresolved retained-entry boundary")
        system=compact.get("systemMessage")
        if not isinstance(system,dict) or system.get("role")!="system":
            raise UnknownContext("missing compacted system checkpoint")
        messages.append(dict(role="system",source="system",text=system_text(system)))
        messages.append(dict(role="user",source="summary",
                             text=SUMMARY_PREFIX+compact["summary"]+"\n</summary>"))
        path=([e for e in path[start:latest] if e.get("message",{}).get("role")!="system"]
              +path[latest+1:])
    pending=set()
    for entry in path:
        if entry["type"]!="message":
            continue
        m=entry["message"]
        role=m["role"]
        if role not in ("system","assistant","user","toolResult"):
            raise UnknownContext("unsupported message role")
        place={"system":"system","assistant":"assistant","toolResult":"tool","user":"later-user"}[role]
        if role=="user" and entry["id"]==user_one:
            place="turn1"
        if role=="system" and messages:
            raise UnknownContext("incremental system prompt update")
        rendered=system_text(m) if role=="system" else text(m["content"])
        row=dict(role="tool" if role=="toolResult" else role,source=place,text=rendered)
        if role=="assistant" and isinstance(m["content"],list):
            if m.get("stopReason") in ("error", "aborted"):
                raise UnknownContext("interrupted assistant history")
            calls=[b for b in m["content"] if b["type"]=="toolCall"]
            thoughts=[b for b in m["content"] if b["type"]=="thinking" and b.get("thinking","").strip()]
            if any(b.get("redacted") for b in m["content"] if b["type"]=="thinking") or any(
                b.get("thoughtSignature") for b in calls
            ):
                raise UnknownContext("unsupported reasoning replay")
            if thoughts:
                field=thoughts[0].get("thinkingSignature")
                if m.get("model")!="local65k" or m.get("api")!="openai-completions" or field not in REASONING_FIELDS:
                    raise UnknownContext("unverified reasoning replay")
                if any(b.get("thinkingSignature")!=field for b in thoughts):
                    raise UnknownContext("mixed reasoning replay fields")
                row[field]="\n".join(b["thinking"] for b in thoughts)
            if calls:
                row["tools"]=[(c["id"],c["name"],c["arguments"]) for c in calls]
                pending.update(c["id"] for c in calls)
        if role=="toolResult":
            if m["toolCallId"] not in pending:
                raise UnknownContext("orphan result in projected history")
            pending.remove(m["toolCallId"])
            row["tool_result_for"]=m["toolCallId"]
        messages.append(row)
    if pending:
        raise UnknownContext("tool result projection is incomplete")
    return messages


def outbound_view(messages):
    """Normalize OpenAI wire message fields for the offline comparison."""
    projected=[]
    for message in messages:
        role="system" if message["role"]=="developer" else message["role"]
        body=message.get("content") or ""
        row=dict(role=role,text=text(body))
        if "reasoning_details" in message or "reasoning_opaque" in message:
            raise UnknownContext("unsupported wire reasoning replay")
        for field in REASONING_FIELDS:
            if field in message:
                row[field]=message[field]
        if message.get("tool_calls"):
            row["tools"]=[(t["id"],t["function"]["name"],json.loads(t["function"]["arguments"]))
                          for t in message["tool_calls"]]
        if role=="tool":
            row["tool_result_for"]=message["tool_call_id"]
        projected.append(row)
    return projected


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session")
    parser.add_argument("assistant_entry_id")
    args=parser.parse_args()
    with open(args.session) as session:
        entries=[json.loads(line) for line in session]
    try:
        result=at_response(entries,args.assistant_entry_id)
    except UnknownContext as exc:
        parser.exit(2,f"unknown: {exc}\n")
    print(json.dumps(result,indent=2,ensure_ascii=False))
