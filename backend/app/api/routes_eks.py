"""AWS Region + EKS Cluster discovery and live connection endpoints."""

import asyncio
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from app.api.deps import get_auto_monitor, get_eks_connector
from app.services.auto_monitor import AutoMonitorService
from app.services.eks_connector import EKSClusterConnector

router = APIRouter(prefix="/api/clusters", tags=["clusters"])


class ConnectEKSRequest(BaseModel):
    region: str = Field(..., min_length=4, max_length=32, pattern=r"^[a-z]{2}-[a-z]+-\d+$")
    cluster_name: str = Field(..., min_length=1, max_length=100, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
    readonly_namespaces: Optional[List[str]] = None


@router.get("/regions")
def list_regions(connector: EKSClusterConnector = Depends(get_eks_connector)):
    return {"regions": connector.list_regions()}


@router.get("/eks")
async def list_eks_clusters(
    region: str = Query(..., min_length=4, max_length=32, pattern=r"^[a-z]{2}-[a-z]+-\d+$"),
    connector: EKSClusterConnector = Depends(get_eks_connector),
):
    return await asyncio.to_thread(connector.list_eks_clusters, region)


@router.get("/active")
def get_active_cluster(connector: EKSClusterConnector = Depends(get_eks_connector)):
    return connector.get_active_cluster()


@router.post("/connect")
async def connect_eks_cluster(
    payload: ConnectEKSRequest,
    connector: EKSClusterConnector = Depends(get_eks_connector),
    monitor: AutoMonitorService = Depends(get_auto_monitor),
):
    try:
        info = await asyncio.to_thread(
            connector.connect_eks_cluster,
            payload.region,
            payload.cluster_name,
            payload.readonly_namespaces,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unable to connect to EKS cluster '{payload.cluster_name}' in '{payload.region}': {exc}",
        )

    # Immediately trigger a fresh background scan on the newly connected cluster
    scan = await asyncio.to_thread(monitor.scan_once, True)
    return {"connected": True, "cluster": info, "initial_scan": scan}


@router.post("/disconnect")
def disconnect_cluster(
    connector: EKSClusterConnector = Depends(get_eks_connector),
):
    return {"disconnected": True, "cluster": connector.disconnect_to_default()}
