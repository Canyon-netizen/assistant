"""Test paper_review skill — schema validation."""
import pytest
import pydantic
from skills.research.paper_review import parse_review, PaperReview, ReviewPoint


class TestReviewPoint:
    def test_valid_point(self):
        p = ReviewPoint(claim="The method is novel", evidence="Sec 2", suggestion="Add comparison")
        assert p.claim == "The method is novel"
        assert p.evidence == "Sec 2"

    def test_claim_too_short(self):
        with pytest.raises(pydantic.ValidationError):
            ReviewPoint(claim="Too", evidence="", suggestion="")  # Only 3 chars, min is 5


class TestPaperReview:
    def test_valid_review(self):
        review = PaperReview(
            summary="This paper presents a novel method for X that achieves SOTA.",
            strengths=[ReviewPoint(claim="Strong empirical results and good baseline comparison")],
            weaknesses=[ReviewPoint(claim="Limited ablation study missing key ablations")],
            soundness=3,
            contribution=4,
            presentation=3,
            overall=7,
            recommendation="weak_accept",
        )
        assert review.overall == 7
        assert review.recommendation == "weak_accept"

    def test_overall_out_of_range(self):
        with pytest.raises(pydantic.ValidationError):
            PaperReview(
                summary="A valid summary that is longer than 20 characters here.",
                strengths=[ReviewPoint(claim="Good baseline and strong results comparison")],
                weaknesses=[ReviewPoint(claim="Limited ablation study missing key details")],
                soundness=3, contribution=3, presentation=3,
                overall=11,  # Out of range (1-10)
                recommendation="weak_accept",
            )

    def test_soundness_out_of_range(self):
        with pytest.raises(pydantic.ValidationError):
            PaperReview(
                summary="A valid summary that is longer than 20 characters here.",
                strengths=[ReviewPoint(claim="Good baseline and strong results comparison")],
                weaknesses=[ReviewPoint(claim="Limited ablation study missing key details")],
                soundness=5,  # Out of range (1-4)
                contribution=3, presentation=3,
                overall=7,
                recommendation="weak_accept",
            )

    def test_empty_strengths(self):
        with pytest.raises(pydantic.ValidationError):
            PaperReview(
                summary="A valid summary that is longer than 20 characters here.",
                strengths=[],  # Must have at least 1
                weaknesses=[ReviewPoint(claim="Limited ablation study missing key details")],
                soundness=3, contribution=3, presentation=3,
                overall=7,
                recommendation="weak_accept",
            )

    def test_invalid_recommendation(self):
        with pytest.raises(pydantic.ValidationError):
            PaperReview(
                summary="A valid summary that is longer than 20 characters here.",
                strengths=[ReviewPoint(claim="Good baseline and strong results comparison")],
                weaknesses=[ReviewPoint(claim="Limited ablation study missing key details")],
                soundness=3, contribution=3, presentation=3,
                overall=7,
                recommendation="maybe",  # Invalid
            )

    def test_questions_cleaned(self):
        review = PaperReview(
            summary="Test summary for question cleaning validation purpose here.",
            strengths=[ReviewPoint(claim="Good baseline and strong results comparison")],
            weaknesses=[ReviewPoint(claim="Limited ablation study missing key details")],
            questions=["Q1", "", "  Q2  "],
            soundness=3, contribution=3, presentation=3,
            overall=7,
            recommendation="weak_accept",
        )
        assert review.questions == ["Q1", "Q2"]


class TestParseReview:
    def test_valid_dict(self):
        data = {
            "summary": "A valid summary that is longer than 20 characters here.",
            "strengths": [{"claim": "Good baseline and strong results comparison"}],
            "weaknesses": [{"claim": "Limited ablation study missing key details"}],
            "soundness": 3, "contribution": 3, "presentation": 3,
            "overall": 7, "recommendation": "accept",
        }
        result = parse_review(data)
        assert result["valid"] is True
        assert "review" in result

    def test_invalid_dict(self):
        data = {"summary": "Too short for validation", "overall": 11}
        result = parse_review(data)
        assert result["valid"] is False
        assert "errors" in result

    def test_json_string(self):
        data = '{"summary": "A valid summary that is longer than 20 characters here.", "strengths": [{"claim": "Good baseline and strong results comparison"}], "weaknesses": [{"claim": "Limited ablation study missing key details"}], "soundness": 3, "contribution": 3, "presentation": 3, "overall": 7, "recommendation": "accept"}'
        result = parse_review(data)
        assert result["valid"] is True

    def test_markdown_fence(self):
        """LLM often wraps JSON in markdown fences"""
        data = '''```json
{
  "summary": "A valid summary that is longer than 20 characters here.",
  "strengths": [{"claim": "Good baseline and strong results comparison"}],
  "weaknesses": [{"claim": "Limited ablation study missing key details"}],
  "soundness": 3,
  "contribution": 3,
  "presentation": 3,
  "overall": 7,
  "recommendation": "accept"
}
```'''
        result = parse_review(data)
        assert result["valid"] is True

    def test_invalid_json_string(self):
        result = parse_review("not valid json")
        assert result["valid"] is False
        assert "JSON 解析失败" in result["errors"][0]
