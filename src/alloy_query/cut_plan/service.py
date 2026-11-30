from .algorithm import calculate, make_cut_plan_receipt
from .contracts import STAGE, StageInputError, decode, inventory

__all__ = ["execute", "inspect", "plan", "schema"]
schema = inventory
from ..receipt import digest, seal


def evaluate(values):
    document = decode(values)
    try:
        return document, calculate(document)
    except (KeyError, TypeError, ValueError, ArithmeticError) as error:
        raise StageInputError(
            [{"field": "business_data", "kind": "invalid_value", "detail": str(error)}]
        ) from error


def execute(values):
    return evaluate(values)[1]


def inspect(values):
    document, result = evaluate(values)
    relevant = document.model_dump(mode="json", exclude_unset=True)
    return dict(
        stage=STAGE,
        input_sha256=digest(relevant),
        output_sha256=digest(result),
        inputs=sorted(relevant),
        outputs=sorted(result),
        data=result,
        observations=make_cut_plan_receipt(document, result),
    )


def plan(values):
    record = inspect(values)
    return seal(values, [record], record["data"], completed=True)
