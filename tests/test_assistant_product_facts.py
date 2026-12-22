import unittest

from app.schemas import ChatRequest
from app.services.assistant import prepare_product_facts_answer
from app.services.site_context import SiteLookup, SiteRecord, SiteResearch


class ProductFactsAnswerTests(unittest.TestCase):
    def test_identity_answer_includes_live_blend_description_and_facts(self):
        record = SiteRecord(
            id="product-6847",
            title="October",
            url="https://beanff.uatsphere.ca/product/october/",
            content=(
                "Product description: October is built to disappear into the background of a morning. "
                "It carries the lowest acidity of anything we blend, with a round, weighty body. "
                "Cocoa and toasted nut sit low in the cup, and the finish fades rather than lingers.\n"
                "Origins: Brazil, Ethiopia Yirgacheffe, Colombia\n"
                "Flavor notes: Cocoa, Brown Sugar, Chocolate\n"
                "Roast: Medium\n"
                "Process: Natural&Washed"
            ),
            product_id=6847,
        )
        research = SiteResearch(
            product_lookup=SiteLookup(status="found", query="October", records=[record]),
            guide_lookup=SiteLookup(status="not_requested", query="October"),
        )
        request = ChatRequest(model="openai/gpt-4o", question="what is october", locale="en_US")

        answer = prepare_product_facts_answer(request, research)

        self.assertIsNotNone(answer)
        self.assertIn("It is built to disappear into the background of a morning", answer.no_evidence.answer)
        self.assertIn("round, weighty body", answer.no_evidence.answer)
        self.assertIn("Cocoa and toasted nut", answer.no_evidence.answer)
        self.assertIn("Brazil, Ethiopia Yirgacheffe, Colombia", answer.no_evidence.answer)
        self.assertIn("Cocoa, Brown Sugar, Chocolate", answer.no_evidence.answer)
        self.assertIn("The listed roast level is Medium", answer.no_evidence.answer)
        self.assertIn("The listed process is Natural&Washed", answer.no_evidence.answer)
        self.assertNotIn("..", answer.no_evidence.answer)


if __name__ == "__main__":
    unittest.main()
