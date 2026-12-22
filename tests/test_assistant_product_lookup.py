from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from langgraph.runtime import Runtime

from app.schemas import BrewContext, ChatRequest
from app.services.assistant_slots import CoffeeIntent, SiteQuestion, SlotExtraction
from app.services.assistant_workflow import AssistantContext, _research_site
from app.services.site_context import SiteLookup, SiteRecord, SiteResearch
from app.settings import Settings


def catalog_item(product_id=6847, name="October"):
    return {
        "id": product_id,
        "name": name,
        "price": "18",
        "currency": "CAD",
        "url": "https://beanff.uatsphere.ca/product/october/",
        "description": "",
        "can_add": True,
        "grind_options": ["Whole Beans"],
    }


class ProductGuideLookupTests(IsolatedAsyncioTestCase):
    async def test_equipment_follow_up_uses_exact_catalog_product_id(self):
        request = ChatRequest(
            model="openai/gpt-4o",
            question="espresso machine",
            locale="en_US",
            history=[
                {"role": "user", "content": "what is october"},
                {"role": "assistant", "content": "How can you brew it?"},
            ],
            commerce_context={
                "operation_id": "october-follow-up",
                "catalog": [catalog_item()],
            },
        )
        context = AssistantContext(
            request=request,
            settings=Settings(_env_file=None, wordpress_public_url="https://beanff.uatsphere.ca"),
            request_id="october-follow-up",
            actor_id=None,
        )
        context.extraction = SlotExtraction(
            intent=CoffeeIntent.RECIPE_GUIDANCE,
            history_slots=BrewContext(coffee="October"),
            turn_slots=BrewContext(brewer_device="espresso machine"),
            rewritten_query="October espresso recipe",
            ratio_action_intent="none",
            site_question=SiteQuestion(kind="product", query="October", needs_guide=True),
        )
        research = SiteResearch(
            product_lookup=SiteLookup(
                status="found",
                query="October",
                records=[SiteRecord(
                    id="product-6847",
                    title="October",
                    url="https://beanff.uatsphere.ca/product/october/",
                    content="Flavor notes: Cocoa, Brown Sugar, Chocolate",
                    product_id=6847,
                )],
            ),
            guide_lookup=SiteLookup(status="found", query="october"),
        )
        with patch(
            "app.services.assistant_workflow.research_site",
            new=AsyncMock(return_value=research),
        ) as search:
            await _research_site({}, Runtime(context=context))

        self.assertEqual(search.call_args.args[0].query, "October")
        self.assertTrue(search.call_args.args[0].needs_guide)
        self.assertEqual(search.call_args.kwargs["product_id"], 6847)

