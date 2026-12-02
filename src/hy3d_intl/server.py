"""English STDIO MCP tools. Start-up and discovery never submit paid jobs."""

from __future__ import annotations

from typing import Annotated, Any, Literal

import anyio
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

from .core import (
    APIError,
    GlobalClient,
    build_request,
    capabilities,
    check_config,
    preview,
    validate_wait_options,
)
from .discovery import list_models

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True)
SUBMISSION = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False)

mcp = FastMCP(
    "HY3D Global",
    instructions=(
        "Use hy3d_list_capabilities and hy3d_preview_generation before a generation. "
        "Always select model 3.0 or 3.1 explicitly. hy3d_submit_generation submits one "
        "potentially billable task. Do not retry uncertain submissions. Query or wait "
        "using the returned job ID. The request model is not independent backend-model proof."
    ),
)

Model = Annotated[
    Literal["3.0", "3.1"],
    Field(description="Explicit Global model version. No default or fallback."),
]
Prompt = Annotated[
    str | None,
    Field(
        description=(
            "Text description, 1 to 1024 characters. Combine with an image only in Sketch mode."
        )
    ),
]
ImageURL = Annotated[
    str | None,
    Field(
        description=(
            "HTTPS image URL reachable by Tencent. Remote image contents are not locally validated."
        )
    ),
]
ImagePath = Annotated[
    str | None, Field(description="Absolute local JPEG/PNG/WebP file path; at most 6 MiB.")
]
ImageBase64 = Annotated[
    str | None, Field(description="Raw base64 image, not a data URI. At most 8 MiB encoded.")
]
GenerationType = Annotated[
    Literal["Normal", "LowPoly", "Geometry", "Sketch"],
    Field(
        description=(
            "3.1 supports Normal/Geometry only. "
            "PBR with Geometry is rejected, not silently ignored."
        )
    ),
]
PBR = Annotated[bool, Field(description="Generate PBR materials; not applicable to Geometry.")]
FaceCount = Annotated[
    int | None, Field(description="Optional face count, 3000 to 1500000.", ge=3000, le=1500000)
]
PolygonType = Annotated[
    Literal["triangle", "quadrilateral"] | None,
    Field(description="Only applies to LowPoly on model 3.0."),
]


class ViewImage(BaseModel):
    """An additional view of the same object; supply exactly one image source."""

    model_config = ConfigDict(extra="forbid")
    view: Literal["left", "right", "back", "top", "bottom", "left_front", "right_front"]
    image_url: ImageURL = None
    image_path: ImagePath = None
    image_base64: ImageBase64 = None


Views = Annotated[
    list[ViewImage] | None,
    Field(
        description=(
            "Unique additional JPEG/PNG views; requires a main image. "
            "3.0: left/right/back. 3.1 adds top/bottom/front-45-degree views."
        )
    ),
]


def _request(
    model,
    prompt,
    image_url,
    image_path,
    image_base64,
    generate_type,
    enable_pbr,
    face_count,
    polygon_type,
    multi_view_images,
):
    return build_request(
        model=model,
        prompt=prompt,
        image_url=image_url,
        image_path=image_path,
        image_base64=image_base64,
        generate_type=generate_type,
        enable_pbr=enable_pbr,
        face_count=face_count,
        polygon_type=polygon_type,
        multi_view_images=[view.model_dump(exclude_none=True) for view in multi_view_images]
        if multi_view_images is not None
        else None,
    )


@mcp.tool(annotations=READ_ONLY)
def hy3d_list_capabilities() -> dict[str, Any]:
    """List documented Global models, modes, API routing and model-evidence limits. No API calls."""
    return capabilities()


@mcp.tool(annotations=READ_ONLY)
async def hy3d_list_models(
    live: Annotated[
        bool, Field(description="Query current TokenHub catalog using existing thcli login.")
    ] = False,
    check_access: Annotated[
        bool, Field(description="Also check account activation/funding; requires live=true.")
    ] = False,
    region: Annotated[
        Literal["ap-singapore", "na-siliconvalley", "eu-frankfurt"],
        Field(description="International request region to check."),
    ] = "ap-singapore",
    profile: Annotated[
        str | None, Field(description="Existing thcli profile; credentials are never copied.")
    ] = None,
) -> dict[str, Any]:
    """Discover TokenHub HY3D models. Offline snapshot by default; optional live account check.

    Uses only read-only control-plane queries. Online does not mean account activated.
    No generation, free-quota claim, activation, API-key creation or login is performed.
    TokenHub model IDs are not accepted by the legacy generation tool.
    """
    from functools import partial

    return await anyio.to_thread.run_sync(
        partial(
            list_models,
            live=live,
            check_access=check_access,
            region=region,
            profile=profile,
        )
    )


@mcp.tool(annotations=READ_ONLY)
def hy3d_check_config() -> dict[str, Any]:
    """Check credential presence and international routing. No secrets or API calls."""
    return check_config()


@mcp.tool(annotations=READ_ONLY)
def hy3d_preview_generation(
    model: Model,
    prompt: Prompt = None,
    image_url: ImageURL = None,
    image_path: ImagePath = None,
    image_base64: ImageBase64 = None,
    generate_type: GenerationType = "Normal",
    enable_pbr: PBR = False,
    face_count: FaceCount = None,
    polygon_type: PolygonType = None,
    multi_view_images: Views = None,
) -> dict[str, Any]:
    """Preview an exact request without credentials, network calls or charges."""
    return preview(
        _request(
            model,
            prompt,
            image_url,
            image_path,
            image_base64,
            generate_type,
            enable_pbr,
            face_count,
            polygon_type,
            multi_view_images,
        )
    )


@mcp.tool(annotations=SUBMISSION)
async def hy3d_submit_generation(
    model: Model,
    prompt: Prompt = None,
    image_url: ImageURL = None,
    image_path: ImagePath = None,
    image_base64: ImageBase64 = None,
    generate_type: GenerationType = "Normal",
    enable_pbr: PBR = False,
    face_count: FaceCount = None,
    polygon_type: PolygonType = None,
    multi_view_images: Views = None,
) -> dict[str, Any]:
    """Submit ONE potentially billable Global Pro generation. No retries or model fallback.

    Preserve the returned provider response and request evidence in the client conversation.
    Model evidence describes the request, not an independently verified backend checkpoint.
    After an uncertain failure, check the original operation before any resubmission.
    """
    body = _request(
        model,
        prompt,
        image_url,
        image_path,
        image_base64,
        generate_type,
        enable_pbr,
        face_count,
        polygon_type,
        multi_view_images,
    )
    return await anyio.to_thread.run_sync(GlobalClient().submit, body)


@mcp.tool(annotations=READ_ONLY)
async def hy3d_query_job(
    job_id: Annotated[
        str, Field(description="Job ID returned by the original Global Pro submission.")
    ],
) -> dict[str, Any]:
    """Query one original Global Pro job. Preserve provider fields; never submit."""
    return await anyio.to_thread.run_sync(GlobalClient().query, job_id)


@mcp.tool(annotations=READ_ONLY)
async def hy3d_wait_job(
    job_id: Annotated[str, Field(description="Job ID from the original Global Pro submission.")],
    max_queries: Annotated[
        int, Field(description="Bounded number of queries, 1 to 60.", ge=1, le=60)
    ] = 3,
    interval_seconds: Annotated[
        float, Field(description="Seconds between queries, 0 to 60.", ge=0, le=60)
    ] = 10,
) -> dict[str, Any]:
    """Poll only the original job. WAIT/RUN are pending; DONE/FAIL are terminal.

    polling_exhausted means the job is still pending, not cancelled. Default: 3 queries, 10s apart.
    Increase the client's timeout for longer polling. No submission or automatic retry.
    """
    validate_wait_options(max_queries, interval_seconds)
    client = GlobalClient()
    for index in range(max_queries):
        await anyio.lowlevel.checkpoint()
        result = await anyio.to_thread.run_sync(client.query, job_id)
        status = result["provider_response"].get("Status")
        if status not in {"WAIT", "RUN", "DONE", "FAIL"}:
            raise APIError("UnknownStatus", "Provider returned an undocumented job status")
        result["queries_performed"] = index + 1
        result["polling_exhausted"] = False
        if status in {"DONE", "FAIL"}:
            return result
        if index + 1 < max_queries:
            await anyio.sleep(interval_seconds)
    result["polling_exhausted"] = True
    return result


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
