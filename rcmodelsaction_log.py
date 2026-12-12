[1mdiff --git a/src/models/action_log.py b/src/models/action_log.py[m
[1mindex 1f41ca1..9f1dd43 100644[m
[1m--- a/src/models/action_log.py[m
[1m+++ b/src/models/action_log.py[m
[36m@@ -25,6 +25,7 @@[m [mclass VerifiedActionStep(BaseModel):[m
     verification_status: Literal["passed", "failed", "not_checked"][m
     retry_count: int = Field(default=0, ge=0)[m
     timestamp: datetime[m
[32m+[m[32m    error_category: str | None = None[m
 [m
 [m
 class AssertionRecord(BaseModel):[m
[36m@@ -63,3 +64,4 @@[m [mclass WorkflowExecutionLog(BaseModel):[m
     steps: list[VerifiedActionStep] = Field(default_factory=list)[m
     assertions: list[AssertionRecord] = Field(default_factory=list)[m
     token_telemetry: TokenTelemetry = Field(default_factory=TokenTelemetry)[m
[32m+[m[32m    workflow_id: str | None = None[m
