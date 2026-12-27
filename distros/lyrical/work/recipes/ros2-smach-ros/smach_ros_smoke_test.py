#!/usr/bin/env python3
"""Smoke test for smach_ros, on one node.

Runs a state machine with a plain state, a ServiceState (std_srvs/Trigger) and a
MonitorState (std_msgs/Empty) while an IntrospectionServer publishes its structure and
status (this loads rclpy, the RMW and the type support of the packages smach_ros uses),
checks the outcome and the userdata, then destroys everything.
"""

import sys
import threading
import time

import rclpy
from rclpy.executors import SingleThreadedExecutor
from std_msgs.msg import Empty
from std_srvs.srv import Trigger

import smach
import smach_ros

TIMEOUT_SEC = 30.0
PUBLISH_DELAY_SEC = 0.5


class Setup(smach.State):
    def __init__(self):
        smach.State.__init__(self, outcomes=["done"], output_keys=["visited"])

    def execute(self, userdata):
        userdata.visited = ["SETUP"]
        return "done"


def main() -> int:
    rclpy.init()
    node = rclpy.create_node("smach_ros_smoke_test")

    def trigger_cb(request, response):
        response.success = True
        response.message = "triggered"
        return response

    # Same node, so the same DDS participant: no network discovery is involved.
    service = node.create_service(Trigger, "smach_smoke_trigger", trigger_cb)
    publisher = node.create_publisher(Empty, "smach_smoke_topic", 1)

    sm = smach.StateMachine(outcomes=["succeeded", "failed"])
    sm.userdata.message = ""
    with sm:
        smach.StateMachine.add("SETUP", Setup(), transitions={"done": "TRIGGER"})
        smach.StateMachine.add(
            "TRIGGER",
            smach_ros.ServiceState(node, "smach_smoke_trigger", Trigger, response_slots=["success", "message"]),
            transitions={"succeeded": "WAIT_FOR_MESSAGE", "aborted": "failed", "preempted": "failed"},
        )
        smach.StateMachine.add(
            "WAIT_FOR_MESSAGE",
            smach_ros.MonitorState(node, "smach_smoke_topic", Empty, lambda userdata, msg: True, max_checks=1),
            transitions={"valid": "succeeded", "invalid": "failed", "preempted": "failed"},
        )

    waiting_since = []

    # MonitorState raises for a message that arrives before it executes (smach_ros 3.0.3).
    def publish_when_waiting():
        if "WAIT_FOR_MESSAGE" not in sm.get_active_states():
            return
        if not waiting_since:
            waiting_since.append(time.monotonic())
        elif time.monotonic() - waiting_since[0] >= PUBLISH_DELAY_SEC:
            publisher.publish(Empty())

    timer = node.create_timer(0.1, publish_when_waiting)

    executor = SingleThreadedExecutor()
    executor.add_node(node)
    spinner = threading.Thread(target=executor.spin, daemon=True)
    spinner.start()

    introspection = smach_ros.IntrospectionServer("smach_ros_smoke_test_introspection", sm, "/SM_ROOT")
    introspection.start()

    result = {}
    runner = threading.Thread(target=lambda: result.update(outcome=sm.execute()), daemon=True)
    runner.start()
    runner.join(TIMEOUT_SEC)
    if runner.is_alive():
        sm.request_preempt()
        runner.join(5.0)

    outcome = result.get("outcome")
    ok = (
        outcome == "succeeded"
        and sm.userdata.visited == ["SETUP"]
        and sm.userdata.success is True
        and sm.userdata.message == "triggered"
    )
    if ok:
        print("smach_ros smoke test: state machine finished with", outcome)
    else:
        print(f"smach_ros smoke test: outcome {outcome!r} within {TIMEOUT_SEC} s", file=sys.stderr)

    introspection.stop()
    introspection.executor.shutdown()
    timer.cancel()
    executor.shutdown()
    spinner.join(5.0)
    introspection.destroy_node()
    node.destroy_node()
    rclpy.shutdown()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
