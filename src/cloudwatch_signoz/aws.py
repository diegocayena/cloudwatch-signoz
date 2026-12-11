from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

import boto3
import botocore.session
from botocore.config import Config as BotoConfig
from botocore.credentials import DeferredRefreshableCredentials

from .config import Target

T_FAMILY = re.compile(r"^t\d+[a-z]*\.")
EBS_RESTART_TYPES = ("t3.micro", "t3a.micro")
METRICS = {
    "CPUCreditBalance": ("aws.ec2.cpu_credit_balance", "{credit}", "EC2 CPU burst credits available"),
    "EBSIOBalance%": ("aws.ec2.ebs_io_balance", "%", "EC2 EBS I/O burst credits remaining (percent)"),
}


@dataclass(frozen=True)
class Instance:
    instance_id: str
    instance_type: str
    name: str = ""
    user_id: str = ""
    cpu_credit_mode: str = ""


@dataclass(frozen=True)
class Sample:
    account: str
    region: str
    instance: Instance
    value: float
    timestamp: datetime
    metric: str = "CPUCreditBalance"
    restart_result: str = ""


def _chunks(values: list[Instance], size: int) -> Iterable[list[Instance]]:
    for offset in range(0, len(values), size):
        yield values[offset : offset + size]


class AwsTargetClient:
    def __init__(self, target: Target, base_session: Any | None = None) -> None:
        self.target = target
        session = base_session or boto3.Session()
        client_config = BotoConfig(
            connect_timeout=10, read_timeout=30,
            retries={"mode": "standard", "total_max_attempts": 3},
        )
        if target.role_arn:
            params: dict[str, str] = {
                "RoleArn": target.role_arn,
                "RoleSessionName": "cloudwatch-signoz",
            }
            if target.external_id:
                params["ExternalId"] = target.external_id
            sts = session.client("sts", region_name=target.region, config=client_config)

            def refresh():
                creds = sts.assume_role(**params)["Credentials"]
                return {
                    "access_key": creds["AccessKeyId"],
                    "secret_key": creds["SecretAccessKey"],
                    "token": creds["SessionToken"],
                    "expiry_time": creds["Expiration"].isoformat(),
                }

            # Botocore owns expiry checks and the refresh lock. Deferred loading
            # keeps a failing role from preventing other targets from starting.
            role_session = botocore.session.get_session()
            role_session._credentials = DeferredRefreshableCredentials(
                refresh_using=refresh, method="assume-role",
            )
            session = boto3.Session(botocore_session=role_session)
        self.ec2 = session.client("ec2", region_name=target.region, config=client_config)
        self.cloudwatch = session.client("cloudwatch", region_name=target.region, config=client_config)

    def discover_instances(self) -> list[Instance]:
        paginator = self.ec2.get_paginator("describe_instances")
        instances: list[Instance] = []
        for page in paginator.paginate(
            Filters=[{"Name": "instance-state-name", "Values": ["pending", "running"]}]
        ):
            for reservation in page["Reservations"]:
                for item in reservation["Instances"]:
                    instance_type = item["InstanceType"]
                    if not T_FAMILY.match(instance_type):
                        continue
                    tags = {tag["Key"]: tag["Value"] for tag in item.get("Tags", [])}
                    instances.append(Instance(
                        item["InstanceId"], instance_type,
                        tags.get("Name", ""), tags.get("UserID", ""),
                    ))
        credit_modes: dict[str, str] = {}
        for batch in _chunks(instances, 1000):
            params: dict[str, Any] = {
                "InstanceIds": [instance.instance_id for instance in batch],
            }
            while True:
                response = self.ec2.describe_instance_credit_specifications(**params)
                for specification in response.get("InstanceCreditSpecifications", []):
                    mode = specification.get("CpuCredits")
                    if mode in {"standard", "unlimited"}:
                        credit_modes[specification["InstanceId"]] = mode
                token = response.get("NextToken")
                if not token:
                    break
                params["NextToken"] = token
        return [replace(instance, cpu_credit_mode=credit_modes.get(instance.instance_id, ""))
                for instance in instances]

    def discover_restart_candidates(self) -> list[Instance]:
        paginator = self.ec2.get_paginator("describe_instances")
        instances = []
        for page in paginator.paginate(Filters=[
            {"Name": "instance-state-name", "Values": ["running"]},
            {"Name": "instance-type", "Values": list(EBS_RESTART_TYPES)},
            {"Name": "root-device-type", "Values": ["ebs"]},
        ]):
            for reservation in page["Reservations"]:
                for item in reservation["Instances"]:
                    tags = {tag["Key"]: tag["Value"] for tag in item.get("Tags", [])}
                    instances.append(Instance(
                        item["InstanceId"], item["InstanceType"], tags.get("Name", ""), tags.get("UserID", "")
                    ))
        return instances

    def restart_instance_status(self, instance_id: str) -> tuple[str, str, str]:
        response = self.ec2.describe_instances(InstanceIds=[instance_id])
        item = response["Reservations"][0]["Instances"][0]
        return item["State"]["Name"], item["InstanceType"], item["RootDeviceType"]

    def collect(
        self, instances: list[Instance], lookback_seconds: int,
        metrics: tuple[str, ...] = tuple(METRICS),
    ) -> list[Sample]:
        # CloudWatch permits up to 500 MetricDataQueries in one request.
        end = datetime.now(timezone.utc)
        start = end - timedelta(seconds=lookback_seconds)
        samples: list[Sample] = []
        if not metrics:
            return samples
        for batch in _chunks(instances, 500 // len(metrics)):
            requested = [(instance, metric) for instance in batch for metric in metrics]
            queries = [
                {
                    "Id": f"m{index}",
                    "MetricStat": {
                        "Metric": {
                            "Namespace": "AWS/EC2",
                            "MetricName": metric,
                            "Dimensions": [{"Name": "InstanceId", "Value": instance.instance_id}],
                        },
                        "Period": 300,
                        "Stat": "Average",
                    },
                    "ReturnData": True,
                }
                for index, (instance, metric) in enumerate(requested)
            ]
            response = self.cloudwatch.get_metric_data(
                MetricDataQueries=queries,
                StartTime=start,
                EndTime=end,
                ScanBy="TimestampDescending",
            )
            by_id = {f"m{i}": item for i, item in enumerate(requested)}
            for result in response.get("MetricDataResults", []):
                if result.get("Values") and result.get("Timestamps"):
                    samples.append(
                        Sample(
                            self.target.account,
                            self.target.region,
                            by_id[result["Id"]][0],
                            float(result["Values"][0]),
                            result["Timestamps"][0],
                            by_id[result["Id"]][1],
                        )
                    )
        return samples

