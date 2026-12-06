from __future__ import annotations

import logging
import threading
import time
from contextvars import copy_context
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Callable

from botocore.exceptions import ClientError

from opentelemetry import trace

from .aws import AwsTargetClient, Instance, Sample
from .config import Config
from .signoz import SignozClient
from .telemetry import Telemetry

LOG = logging.getLogger(__name__)


class CollectorService:
    def __init__(
        self,
        config: Config,
        client_factory: Callable = AwsTargetClient,
        signoz: SignozClient | None = None,
        telemetry: Telemetry | None = None,
    ) -> None:
        self.config = config
        self.telemetry = telemetry or Telemetry()
        self.clients = [client_factory(target) for target in config.targets]
        self.signoz = signoz or SignozClient(
            config.signoz_endpoint, config.signoz_ingestion_key, config.request_timeout_seconds
        )
        self.instances: dict[object, list[Instance]] = {}
        self.last_discovery: dict[object, float] = {}
        self.last_ebs_collection: dict[object, float] = {}

    def _discover_if_due(self) -> None:
        for client in self.clients:
            if (
                client in self.last_discovery
                and time.monotonic() - self.last_discovery[client] < self.config.discovery_interval_seconds
            ):
                continue
            attributes = self._attributes(client)
            try:
                with self.telemetry.operation("aws.discover", attributes):
                    discovered = client.discover_instances()
                    self.telemetry.instances.record(len(discovered), attributes)
            except Exception as error:
                self._target_failed("discovery", client, error)
                continue
            self.instances[client] = discovered
            self.last_discovery[client] = time.monotonic()
            LOG.info(
                "discovered_instances count=%d account=%s region=%s",
                len(discovered), client.target.account, client.target.region,
            )

    def _target_failed(self, operation: str, client, error: Exception) -> None:
        trace.get_current_span().set_status(trace.Status(
            trace.StatusCode.ERROR, "One or more AWS targets failed"
        ))
        if isinstance(error, ClientError):
            code = error.response.get("Error", {}).get("Code", "unknown")
            metadata = error.response.get("ResponseMetadata", {})
            details = ""
            if code in {"RequestExpired", "RequestTimeTooSkewed", "RequestInTheFuture"}:
                details = " check_host_clock_and_ntp=true"
                headers = metadata.get("HTTPHeaders", {})
                server_date = headers.get("date") or headers.get("Date")
                if server_date:
                    try:
                        offset = (datetime.now(timezone.utc) - parsedate_to_datetime(server_date)).total_seconds()
                        details += f" local_minus_aws_seconds={offset:.1f}"
                    except (ValueError, TypeError, OverflowError):
                        pass
            LOG.error(
                "%s_failed account=%s region=%s aws_error=%s request_id=%s%s",
                operation, client.target.account, client.target.region,
                code, metadata.get("RequestId", "unknown"), details,
            )
        else:
            LOG.exception("%s_failed account=%s region=%s", operation,
                          client.target.account, client.target.region)

    @staticmethod
    def _attributes(client) -> dict[str, str]:
        return {"cloud.account.id": client.target.account, "cloud.region": client.target.region}

    def _collect(self, client, metrics: tuple[str, ...]) -> list[Sample]:
        attributes = self._attributes(client)
        with self.telemetry.operation("aws.collect", attributes):
            samples = client.collect(self.instances.get(client, []), self.config.lookback_seconds, metrics=metrics)
            self.telemetry.samples.add(len(samples), attributes)
            LOG.info("samples_collected count=%d account=%s region=%s", len(samples), client.target.account, client.target.region)
            return samples

    def run_once(self, *, collect_cpu: bool = True, collect_ebs: bool | None = None) -> int:
        with self.telemetry.operation("collector.cycle"):
            return self._run_once(collect_cpu, collect_ebs)

    def _run_once(self, collect_cpu: bool, collect_ebs: bool | None) -> int:
        self._discover_if_due()
        samples: list[Sample] = []
        started = time.monotonic()
        ebs_due = {
            client for client in self.clients
            if collect_ebs is True or (collect_ebs is None and (
                self.config.ebs_interval_seconds == self.config.interval_seconds
                or client not in self.last_ebs_collection
                or started - self.last_ebs_collection[client] >= self.config.ebs_interval_seconds
            ))
        }
        cpu_metrics = ("CPUCreditBalance",) if collect_cpu else ()
        ebs_completed = set()
        with ThreadPoolExecutor(max_workers=min(10, len(self.clients))) as executor:
            jobs = {
                executor.submit(
                    copy_context().run, self._collect, client,
                    cpu_metrics + (("EBSIOBalance%",) if client in ebs_due else ()),
                ): client
                for client in self.clients
                if client in self.instances and (collect_cpu or client in ebs_due)
            }
            for future in as_completed(jobs):
                client = jobs[future]
                try:
                    samples.extend(future.result())
                    if client in ebs_due:
                        ebs_completed.add(client)
                except Exception as error:
                    self._target_failed("collection", client, error)
        with self.telemetry.operation("signoz.send"):
            self.signoz.send(samples)
            self.telemetry.sent.add(len(samples))
        for client in ebs_completed:
            self.last_ebs_collection[client] = started
        LOG.info("samples_sent count=%d", len(samples))
        return len(samples)

    def run_forever(self, stop: threading.Event | None = None) -> None:
        stop = stop or threading.Event()
        next_cpu = next_ebs = time.monotonic()
        while not stop.is_set():
            started = time.monotonic()
            collect_cpu = started >= next_cpu
            collect_ebs = started >= next_ebs
            if collect_cpu:
                next_cpu += ((started - next_cpu) // self.config.interval_seconds + 1) * self.config.interval_seconds
            if collect_ebs:
                next_ebs += ((started - next_ebs) // self.config.ebs_interval_seconds + 1) * self.config.ebs_interval_seconds
            try:
                if collect_cpu or collect_ebs:
                    self.run_once(collect_cpu=collect_cpu, collect_ebs=collect_ebs)
            except Exception:
                LOG.exception("collection_cycle_failed")
            remaining = max(0.0, min(next_cpu, next_ebs) - time.monotonic())
            stop.wait(remaining)

