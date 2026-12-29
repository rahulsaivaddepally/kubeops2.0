"""Continuous pod monitoring control and status endpoints."""

import asyncio

from fastapi import APIRouter, Depends

from app.api.deps import get_auto_monitor
from app.services.auto_monitor import AutoMonitorService

router = APIRouter(prefix="/api/monitor", tags=["monitor"])


@router.get("/status")
def monitor_status(monitor: AutoMonitorService = Depends(get_auto_monitor)):
    return monitor.get_status()


@router.post("/scan-now")
async def monitor_scan_now(monitor: AutoMonitorService = Depends(get_auto_monitor)):
    return await asyncio.to_thread(monitor.scan_once, True)


@router.post("/pause")
def monitor_pause(monitor: AutoMonitorService = Depends(get_auto_monitor)):
    monitor.pause()
    return monitor.get_status()


@router.post("/resume")
def monitor_resume(monitor: AutoMonitorService = Depends(get_auto_monitor)):
    monitor.resume()
    return monitor.get_status()
