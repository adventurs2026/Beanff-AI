from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from app.schemas import ChatRequest
from app.services.assistant_slots import CoffeeIntent, extract_slots
from app.settings import Settings


def catalog_item(name="October"):
    return {
        "id": 6847,
        "name": name,
        "price": "18",
        "currency": "CAD",
        "url": "[https://beanff.uatsphere.ca/product/october/](https://beanff.uatsphere.ca/product/october/)",
        "description": "",
        "can_add": True,
        "grind_options": [
            "Whole Beans",
            "Ground: French Press",
            "Ground: Pour Over",
            "Ground: Drip",
            "Ground: Aeropress",
        ],
    }


def request(question, products=None):
    return ChatRequest(
        model="openai/gpt-4o",
        question=question,
        locale="en_US",
        history=[],
        commerce_context={
            "operation_id": "october-test",
            "catalog": products if products is not None else [catalog_item()],
        },
    )


class CatalogProductIdentityTests(IsolatedAsyncioTestCase):
    async def test_product_identity_uses_catalog_without_model_extraction(self):
        with patch(
            "app.services.assistant_slots.complete_with_tools",
            new=AsyncMock(side_effect=AssertionError("model extraction must be skipped")),
        ) as model:
            result = await extract_slots(request("what is october"), Settings(_env_file=None))

        self.assertEqual(result.intent, CoffeeIntent.GENERAL)
        self.assertEqual(result.rewritten_query, "October")
        self.assertEqual(result.ratio_action_intent, "none")
        self.assertFalse(result.continues_prior_intent)
        self.assertEqual(result.turn_relation, "new_request")
        self.assertIsNone(result.turn_slots.coffee)
        self.assertEqual(result.site_question.kind, "product")
        self.assertEqual(result.site_question.query, "October")
        self.assertFalse(result.site_question.needs_guide)
        model.assert_not_awaited()

    async def test_non_identity_and_ambiguous_requests_keep_model_extraction(self):
        arguments = {
            "intent": "general",
            "rewritten_query": "test request",
            "ratio_action_intent": "none",
        }
        model = AsyncMock(return_value=("", [{
            "function": {
                "name": "extract_coffee_context",
                "arguments": arguments,
            },
        }]))
        cases = [
            request("What is October's recipe?"),
            request("Add October to my cart"),
            request("What is an unknown coffee?"),
            request("What is October?", [catalog_item(), {**catalog_item(), "id": 6848}]),
        ]
        with patch("app.services.assistant_slots.complete_with_tools", new=model):
            for item in cases:
                await extract_slots(item, Settings(_env_file=None))

        self.assertEqual(model.await_count, len(cases))
