# Factory multilingual communication MVP

## Scope
Phase 1: Chinese and Egyptian Arabic, one-to-one push-to-talk, original transcript and translated audio, delivery state, history, reviewed terminology, authorized recordings, LAN operation. Phase 2: Bengali, group communication, IP terminal adapter and continuous streaming.

## Architecture
Retain PolyTalk ASR/MT/TTS providers and streaming pipeline. Add authenticated employee messaging, tenant-scoped persistence, reviewed versioned terminology, recording access controls and model evaluation. Browser interface supports zh-CN and ar-EG with RTL. Map locale codes to actual provider capabilities; do not assume generic Arabic is Egyptian Arabic.

## Implementation order
1. Deterministic quality checks and unit tests.
2. Authentication, employee directory, persistent conversations, idempotent message delivery and acknowledgements.
3. PTT audio integration, provider adapters, original and translated audio playback.
4. Terminology import, review, immutable publication snapshots and rollback.
5. Recording consent, provenance, retention and feedback review.
6. Local model configuration, HTTPS, offline startup, backup and recovery.

## Acceptance gates
No mock result counts as real language validation. Test both directions with native speakers, production noise, quantities, units, negation, model numbers and code-switching. Test recipient offline, duplicate retry, restart and complete WAN disconnection. Keep training and held-out evaluation separated by speaker and collection batch.

## Security and licensing
No employee data, real recordings or API keys in this public repository. Review AGPL obligations and model/voice licenses before production. Use scoped credentials and authenticated audio access. Do not expose unauthenticated upstream endpoints publicly.

## Status
Development baseline only; no production deployment or real-model validation yet.
