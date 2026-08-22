# AutoETL — the agentic half

Three diagrams: which task fires when, the fix-it loop, and where wrongness gets caught.

---

## 1. Intake — which agent task fires

```mermaid
flowchart TB
    F(["file added via /inbox/add"]) --> FP["fingerprint<br/>delimiter · encoding · ncols · header"]
    FP --> M{"match on pattern<br/>+ structure + file_format"}

    M -->|"exactly 1"| JOB(["create job"])
    M -->|"2 or more — ambiguous"| T
    M -->|"zero"| D

    subgraph SB ["sandbox · reads /data/samples · writes /data/proposals"]
        T["<b>triage</b><br/>match + confidence<br/><i>thinnest task — cut this first</i>"]
        D["<b>draft_schema</b><br/>metadata · fields · patterns · mappings"]
        CK{{"check_sql tool"}}
        D <-->|"before proposing"| CK
    end

    T -->|"picks one"| JOB
    T -->|"none fit"| D
    D --> PR[/"proposal JSON"/]
    PR --> RV["backend validates against strict schema<br/>re-checks every expression itself"]
    RV --> ST["Schema Studio — human reviews, commits"]
    ST --> JOB

    classDef agent fill:#fef3d0,stroke:#c78a00,color:#1a1a1a
    classDef det fill:#dfeaff,stroke:#3b6fd4,color:#1a1a1a
    class T,D,CK agent
    class FP,M,RV,ST det
```

---

## 2. The fix-it loop

```mermaid
flowchart TB
    subgraph PIPE ["ETL engine — one job"]
        I["IMPORT"] --> P["PRECONDITION"] --> MP["MAP"] --> VL["VALIDATE"] --> EX["EXPORT"] --> FIN(["finished"])
    end

    I -.->|"StepError"| CL
    P -.->|"StepError"| CL
    MP -.->|"StepError"| CL
    VL -.->|"StepError"| CL
    EX -.->|"StepError"| CL

    CL["classify → error_class<br/>issue_key = step:field:error_class"]
    CL --> BG{"consumed &lt; retry_budget<br/>for this issue_key?"}
    BG -->|"no"| INT(["INTERRUPTED<br/>human fixes in the panel"])
    BG -->|"yes"| EV["evidence bundle<br/>error excerpt · 5 offending values · raw input<br/>+ the sniffed fingerprint value"]

    subgraph SB2 ["sandbox"]
        FX["<b>fix_issue</b><br/>target_type · target_id · new_value · rationale"]
    end

    EV --> FX
    FX --> PR2[/"proposal JSON"/]
    PR2 --> AP["backend validates + applies<br/>per autonomy mode"]
    AP --> OV[("job_overrides — run-scoped<br/>the committed schema is never touched")]
    OV -.->|"re-enters at the failed step<br/>VALIDATE resumes at MAP"| PIPE
    INT -.->|"human override, same table"| OV

    classDef agent fill:#fef3d0,stroke:#c78a00,color:#1a1a1a
    classDef det fill:#dfeaff,stroke:#3b6fd4,color:#1a1a1a
    class FX agent
    class CL,BG,EV,AP det
```

Budget accounting and apply both sit **outside** the sandbox — the agent never sees its own budget and cannot apply its own proposal.

---

## 3. Where wrongness gets caught — and where it doesn't

```mermaid
flowchart TB
    E["a mapping expression"] --> C1{"<b>draft time</b><br/>check_sql: run on 5 sample rows,<br/>assert the master field's regex"}
    C1 -->|"syntax error"| F1["demote to low confidence<br/>+ TODO expression"]
    C1 -->|"parses, output fails regex"| F2["agent revises before it proposes"]
    C1 -->|"looks right"| C2{"<b>run time</b><br/>VALIDATE: regexp_matches + NULL<br/>on the mapped table"}
    C2 -->|"regex or NULL fail"| F3["fix_issue rewrites the expression"]
    C2 -->|"passes"| G{"but is it the <i>right</i> column?"}
    G -->|"yes"| OK(["correct output"])
    G -->|"wrong column,<br/>right shape"| BAD(["green job, wrong data<br/><b>nothing catches this today</b>"])

    classDef gap fill:#fde0e0,stroke:#c5221f,color:#1a1a1a
    classDef ok fill:#dff3e3,stroke:#1e8e3e,color:#1a1a1a
    class BAD gap
    class OK ok
```

Tier 1 is cheap and currently underused — today it is PREPARE only, so almost everything falls through to tier 2. Tier 3 has no owner.
