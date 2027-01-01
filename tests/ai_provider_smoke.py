"""Transport contract: provider-specific parameters remain scoped to official DeepSeek."""
import json
from unittest.mock import patch
from app import ai_service as a
requests=[]
class FakeResponse:
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def read(self,n):
        return json.dumps({"choices":[{"finish_reason":"stop","message":{"content":"synthetic answer"}}]}).encode()
class FakeOpener:
    def open(self,req,timeout):
        requests.append((req.full_url,json.loads(req.data),timeout))
        return FakeResponse()
messages=[{"role":"user","content":"synthetic only"}]
with patch.object(a.urllib.request,"build_opener",return_value=FakeOpener()):
    for url,model in [
        ("https://api.deepseek.com","deepseek-flash"),
        ("https://api.deepseek.com/v1","deepseek-v4-pro"),
        ("https://custom.example/v1","deepseek-flash"),
        ("https://api.deepseek.com.evil.test","deepseek-flash"),
        ("http://api.deepseek.com","deepseek-flash"),
        ("https://api.deepseek.com","unknown-model"),
    ]:
        cfg={"base_url":url,"model":model,"api_key":"fake-only"}
        assert a._transport(cfg,messages,[],4096)["choices"][0]["message"]["content"]=="synthetic answer"
assert requests[0][1]["thinking"]==requests[1][1]["thinking"]=={"type":"disabled"}
assert all("thinking" not in body for _,body,_ in requests[2:])
assert all(body["max_tokens"]==4096 and timeout>15 for _,body,timeout in requests)
# An ordinary non-structured response never discloses or uses chain-of-thought.
frame=a._reasoning_frame({"choices":[{"message":{"reasoning_content":"fake in-flight reasoning"}}]},{"role":"assistant","content":None,"tool_calls":[]})
assert frame["reasoning_content"]=="fake in-flight reasoning"
assert "length" in a._response_problem({"choices":[{"finish_reason":"length"}]},"",[])[0]
assert not a._response_problem({"choices":[{"finish_reason":"content_filter"}]},"",[])[1]
print("PASS scoped DeepSeek non-thinking transport, generic provider parameters unchanged, increased budget, response status classification")

# Structured tool fields only: never rewrite original message text, date-only
# range values, IDs or explicit local timestamps. Different Compose TZ works.
cfg={"_local_timezone":"America/New_York","_local_now":"2027-01-02T00:30:00-05:00","api_key":""}
raw={"date":"2027-01-02T05:15:00Z","text":"2027-01-02T05:15:00Z","start":"2027-01-02","times":["2027-01-02T14:00:00+09:00"],"items":[{"created":"2027-01-02T05:20:00+00:00"}]}
converted=a._local_tool_data(raw,cfg)
assert converted["date"]=="2027-01-02T00:15:00-05:00"
assert converted["text"]==raw["text"] and converted["start"]==raw["start"]
assert converted["times"]==["2027-01-02T00:00:00-05:00"]
assert converted["items"][0]["created"]=="2027-01-02T00:20:00-05:00" and raw["date"].endswith("Z")
assert "America/New_York" in a._system(cfg) and "2027-01-02T00:30:00-05:00" in a._system(cfg)
print("PASS local timezone conversion of structured evidence only, explicit date-only and message text preserved")
