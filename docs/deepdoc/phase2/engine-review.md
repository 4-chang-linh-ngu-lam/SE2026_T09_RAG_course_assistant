# Existing engine edits for PR 2.4

native/engine.py remains untracked together with earlier supplied Phase 1 source.
Additive review patches do not claim to be a standalone rollback patch for this
shared file. Review the prepared boundary in finalize/_finalize directly:
optional typed PreparedExtraction; exact source/geometry/native-prefix checks;
prepared observations consumed before source binding; structured acquisition
records retained in final attributes; no changes to legacy extract_source API.
All source fingerprint guards for old IDP and Parser continue to run.
