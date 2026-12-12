from learning_service.main import app


def test_public_learning_read_models_are_in_the_generated_openapi_contract():
    paths = app.openapi()["paths"]
    expected = {
        ("/api/v1/questions/{question_id}/versions", "get"),
        ("/api/v1/classrooms/{classroom_id}/assessments", "get"),
        ("/api/v1/assessments/{assessment_id}", "get"),
        ("/api/v1/assignments/{assignment_id}/attempts/mine", "get"),
        ("/api/v1/classrooms/{classroom_id}/active-assessment-attempts/mine", "get"),
        ("/api/v1/assignments/{assignment_id}/submissions", "get"),
        ("/api/v1/attempts/{attempt_id}/grading", "get"),
        ("/api/v1/attempts/{attempt_id}/grade-history", "get"),
        ("/api/v1/classrooms/{classroom_id}/practice-questions", "get"),
        ("/api/v1/classrooms/{classroom_id}/practice-sessions/history", "get"),
        ("/api/v1/attempts/{attempt_id}/practice-feedback", "get"),
        ("/api/v1/classrooms/{classroom_id}/assignments/publish", "post"),
        ("/api/v1/classrooms/{classroom_id}/analytics/me", "get"),
        ("/api/v1/classrooms/{classroom_id}/analytics/students/{student_id}", "get"),
        ("/api/v1/classrooms/{classroom_id}/recommendations/me", "get"),
        ("/api/v1/analytics/school", "get"),
        ("/api/v1/classrooms/{classroom_id}/recommendations/me", "get"),
        ("/api/v1/analytics/school", "get"),
        ("/api/v1/classrooms/{classroom_id}/recommendations/me", "get"),
        ("/api/v1/analytics/school", "get"),
        ("/api/v1/classrooms/{classroom_id}/assessments/drafts", "post"),
        ("/api/v1/assessments/{assessment_id}/draft", "put"),
        ("/api/v1/assessments/{assessment_id}/versions", "post"),
        ("/api/v1/assessments/{assessment_id}/questions/{question_id}/review", "post"),
        ("/api/v1/assessments/{assessment_id}/submit-for-approval", "post"),
        ("/api/v1/assessments/{assessment_id}/review", "post"),
    }
    missing = {(path, method) for path, method in expected if method not in paths.get(path, {})}
    assert not missing
