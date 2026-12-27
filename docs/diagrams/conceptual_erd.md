# Conceptual ERD

The main business concepts, without technical tables. See the [logical ERD](logical_erd.md) for keys.

```mermaid
erDiagram
    COMPANY ||--o{ JOB : offers
    SOURCE ||--o{ PERMISSION_ASSESSMENT : "is approved by"
    SOURCE ||--o{ ADVERT : publishes
    JOB ||--|{ ADVERT : "is advertised as"
    ADVERT ||--|{ SNAPSHOT : "changes over time as"
    JOB ||--o{ SKILL_REQUIREMENT : asks
    SKILL ||--o{ SKILL_REQUIREMENT : "is asked in"
    PROFILE_VERSION ||--o{ USER_SKILL : claims
    SKILL ||--o{ USER_SKILL : "is claimed in"
    JOB ||--o{ EVALUATION : "is scored by"
    SNAPSHOT ||--o{ EVALUATION : "is used in"
    PROFILE_VERSION ||--o{ EVALUATION : "is used in"
    PREFERENCE_VERSION ||--o{ EVALUATION : "is used in"
    SCORING_VERSION ||--o{ EVALUATION : "is used in"
    EVALUATION ||--o{ SKILL_GAP : finds
    JOB ||--o{ APPLICATION : "is pursued by"
    RESUME |o--o{ APPLICATION : "is sent with"
    APPLICATION ||--|{ EVENT : records
```

- A **job** is the opportunity. An **advert** is one source's listing of it. A **snapshot** is what that advert said at one time.
- An **evaluation** always names the snapshot, profile, preferences and scoring configuration it used, so it can be reproduced and is never overwritten.
