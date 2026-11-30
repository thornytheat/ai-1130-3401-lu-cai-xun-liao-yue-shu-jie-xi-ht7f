from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
import math
from typing import Annotated, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    BeforeValidator,
    StrictStr,
    ValidationError,
    model_validator,
)


from typing_extensions import TypedDict


POLICY = "整单多段可在同根库存料上套裁，锯缝按实计入；已切料不退库；修单重排时旧预留能保尽保，但不得让备得齐的单子缺料。"
STAGE = "cut_plan"


def parse_decimal(value) -> Decimal:
    if isinstance(value, bool):
        raise ValueError("布尔值不是有效长度")
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("长度须为有限数值")
        return Decimal(str(value))
    if isinstance(value, str):
        try:
            parsed = Decimal(value.strip())
        except (InvalidOperation, ValueError):
            raise ValueError("无法解析长度数值") from None
        if not parsed.is_finite():
            raise ValueError("长度须为有限数值")
        return parsed
    raise ValueError("无法解析长度数值")


ExactDecimal = Annotated[Decimal, BeforeValidator(parse_decimal)]


class SegmentValueItem(TypedDict):
    ref: StrictStr
    mm: ExactDecimal


class MillStockValueItem(TypedDict):
    grade: StrictStr
    mm: ExactDecimal
    shape: StrictStr
    sku: StrictStr
    temper: StrictStr


class ReservationValueItem(TypedDict):
    ref: StrictStr
    sku: StrictStr


class CutRecordValueItem(TypedDict):
    ref: StrictStr
    sku: StrictStr
    mm: ExactDecimal


class CutPlan(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True, allow_inf_nan=False)

    order: StrictStr
    grade: StrictStr
    temper: StrictStr
    shape: StrictStr
    kerf_mm: ExactDecimal
    segments: list[SegmentValueItem]
    mill_stock: list[MillStockValueItem]
    prior_plan: list[ReservationValueItem] = []
    cut_log: list[CutRecordValueItem] = []

    @model_validator(mode="after")
    def check_document(self) -> Self:
        if not (self.order.strip()):
            raise ValueError("订单号不能为空")
        if not (self.grade.isdigit() and len(self.grade) == 4):
            raise ValueError("牌号应为四位数字")
        if not (self.temper.strip()):
            raise ValueError("调质状态必须指定")
        if not (self.shape.strip()):
            raise ValueError("截面类型必须指定")
        if not (self.kerf_mm >= 0):
            raise ValueError("锯缝不得为负")
        if not (len(self.segments) > 0):
            raise ValueError("整单至少包含一段需求")
        if not (len({s["ref"] for s in self.segments}) == len(self.segments)):
            raise ValueError("段号应唯一")
        if not (all(s["ref"].strip() for s in self.segments)):
            raise ValueError("段号不能为空")
        if not (all(s["mm"] > 0 for s in self.segments)):
            raise ValueError("分段长度须为正")
        if not (
            len({row["sku"] for row in self.mill_stock}) == len(self.mill_stock)
            and all(row["mm"] > 0 for row in self.mill_stock)
        ):
            raise ValueError("料号应唯一且库存料长为正")
        if not (
            all(
                row["grade"].isdigit() and len(row["grade"]) == 4
                for row in self.mill_stock
            )
        ):
            raise ValueError("库存铝材牌号应为四位数字")
        if not (len({r["ref"] for r in self.prior_plan}) == len(self.prior_plan)):
            raise ValueError("旧预留的段号应唯一")
        if not (len({c["ref"] for c in self.cut_log}) == len(self.cut_log)):
            raise ValueError("下锯记录的段号应唯一")
        if not (all(c["mm"] > 0 for c in self.cut_log)):
            raise ValueError("下锯长度须为正")
        if not (
            all(
                c["sku"] in {row["sku"] for row in self.mill_stock}
                for c in self.cut_log
            )
        ):
            raise ValueError("下锯记录的料号须出自账面库存")
        return self


class StageInputError(ValueError):
    def __init__(self, fields: list[dict[str, str]]):
        super().__init__(STAGE + " 输入无效")
        self.stage, self.fields = STAGE, fields


def decode(values: Mapping) -> CutPlan:
    try:
        return CutPlan.model_validate(values)
    except ValidationError as error:
        issues = [
            dict(
                field=".".join(map(str, item["loc"])) or "business_data",
                kind=item["type"],
            )
            for item in error.errors(
                include_input=False, include_context=False, include_url=False
            )
        ]
        for item, issue in zip(error.errors(include_input=False), issues, strict=True):
            if not item["loc"] or item["msg"].startswith("Value error, "):
                issue["detail"] = item["msg"].removeprefix("Value error, ")
        raise StageInputError(issues) from error


def inventory() -> dict:
    model = CutPlan.model_json_schema()
    return dict(
        stage=STAGE,
        policy=POLICY,
        fields=model["properties"],
        required=model["required"],
        definitions=model.get("$defs", {}),
    )
