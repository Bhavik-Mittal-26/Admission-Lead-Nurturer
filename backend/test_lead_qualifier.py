import unittest

from backend.lead_qualifier import (
    InsufficientQualificationEvidence,
    LeadQualificationInput,
    qualify_lead,
)


class LeadQualifierTests(unittest.TestCase):
    def test_hot_requires_strong_intent_and_near_term_readiness(self) -> None:
        result = qualify_lead(
            LeadQualificationInput(
                phone="test-contact",
                interested_course="Computer Science",
                admission_timeline="As soon as possible",
                questions_or_concerns=(
                    "I am very interested in B.Tech CSE. I want to apply as soon "
                    "as possible and start my admission process."
                ),
            )
        )

        self.assertEqual(result.lead_temperature, "HOT")
        self.assertEqual(result.lead_status, "Qualified")
        self.assertIn("apply or begin admission soon", result.reasons[0])

    def test_warm_interest_with_questions_is_not_hot(self) -> None:
        result = qualify_lead(
            LeadQualificationInput(
                phone="test-contact",
                interested_course="Computer Science",
                questions_or_concerns=(
                    "I am interested but want to compare colleges and understand "
                    "the fees before deciding."
                ),
            )
        )

        self.assertEqual(result.lead_temperature, "WARM")
        self.assertEqual(result.lead_status, "Follow Up Warm")

    def test_exploring_and_no_current_plan_is_cold_even_with_near_timeline(self) -> None:
        result = qualify_lead(
            LeadQualificationInput(
                phone="test-contact",
                interested_course="Computer Science",
                preferred_city="Jaipur",
                admission_intake="2027",
                annual_budget="200000 INR",
                admission_timeline="Within 2 months",
                questions_or_concerns=(
                    "I am just exploring options. I do not plan to apply for "
                    "admission currently and have no intention of enrolling at "
                    "this time."
                ),
            )
        )

        self.assertEqual(result.lead_temperature, "COLD")
        self.assertEqual(result.lead_status, "Low Intent")
        self.assertIn("explicitly indicates low current intent", result.reasons[0])

    def test_missing_budget_does_not_prevent_hot_classification(self) -> None:
        result = qualify_lead(
            LeadQualificationInput(
                phone="test-contact",
                admission_timeline="Within 2 months",
                questions_or_concerns="I want to apply as soon as possible.",
            )
        )

        self.assertEqual(result.lead_temperature, "HOT")
        self.assertEqual(result.lead_status, "Qualified")
        self.assertIn("annual_budget", {item.field for item in result.missing_information})
        self.assertTrue(all(item.value == "unknown" for item in result.missing_information))

    def test_missing_timeline_keeps_genuine_interest_warm(self) -> None:
        result = qualify_lead(
            LeadQualificationInput(
                phone="test-contact",
                questions_or_concerns=(
                    "I am interested but want to compare colleges before deciding."
                ),
            )
        )

        self.assertEqual(result.lead_temperature, "WARM")
        self.assertEqual(result.lead_status, "Follow Up Warm")
        self.assertIn("admission_timeline", {item.field for item in result.missing_information})
        self.assertEqual(
            result.next_question,
            "Which course are you interested in?",
        )

    def test_structured_details_without_intent_are_not_classified(self) -> None:
        with self.assertRaises(InsufficientQualificationEvidence):
            qualify_lead(
                LeadQualificationInput(
                    phone="test-contact",
                    interested_course="Computer Science",
                    preferred_city="Jaipur",
                    admission_intake="2027",
                    annual_budget="200000 INR",
                )
            )

    def test_conflicting_readiness_and_low_intent_prompts_clarification(self) -> None:
        result = qualify_lead(
            LeadQualificationInput(
                phone="test-contact",
                admission_timeline="Within 2 months",
                questions_or_concerns=(
                    "I am ready to apply now, but I do not plan to apply currently."
                ),
            )
        )

        self.assertEqual(result.lead_temperature, "WARM")
        self.assertLess(result.confidence, 0.7)
        self.assertIn("conflict", result.reasons[0])
        self.assertIn("Which reflects your current plan", result.next_question)

    def test_budget_does_not_determine_temperature(self) -> None:
        base = {
            "phone": "test-contact",
            "admission_timeline": "Within 2 months",
            "questions_or_concerns": "I want to compare colleges and understand fees.",
        }
        low_budget = qualify_lead(
            LeadQualificationInput(**base, annual_budget="10000 INR")
        )
        high_budget = qualify_lead(
            LeadQualificationInput(**base, annual_budget="1000000 INR")
        )

        self.assertEqual(low_budget.lead_temperature, "WARM")
        self.assertEqual(
            low_budget.lead_temperature,
            high_budget.lead_temperature,
        )


if __name__ == "__main__":
    unittest.main()
