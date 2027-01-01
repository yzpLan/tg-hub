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
