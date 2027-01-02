// Predicts a straight drive at 0.3 m/s for 64 steps of 0.05 s from several headings. The
// robot must end up ahead of where it started: with -ffast-math, xsimd's sin and cos had the
// wrong sign for some of them (https://github.com/RoboStack/robostack/issues/299).
#include <cmath>
#include <cstdio>
#include <memory>

#include "nav2_mppi_controller/motion_models.hpp"
#include "nav2_mppi_controller/optimizer.hpp"

struct Probe : mppi::Optimizer
{
  double ahead(double yaw)
  {
    settings_.model_dt = 0.05f;
    motion_model_ = std::make_shared<mppi::DiffDriveMotionModel>();
    state_.reset(8, 64);
    generated_trajectories_.reset(8, 64);
    state_.vx.fill(0.3f);
    state_.pose.pose.orientation.z = std::sin(yaw / 2);
    state_.pose.pose.orientation.w = std::cos(yaw / 2);
    integrateStateVelocities(generated_trajectories_, state_);
    return generated_trajectories_.x(0, 63) * std::cos(yaw) +
           generated_trajectories_.y(0, 63) * std::sin(yaw);
  }
};

int main()
{
  int wrong = 0;
  for (double yaw : {0.0, 1.0, 1.5708, 2.0, 2.5, 3.14159, -1.0, -2.0}) {
    Probe probe;
    const double ahead = probe.ahead(yaw);
    const bool ok = std::fabs(ahead - 0.96) < 0.03;
    wrong += !ok;
    std::printf("yaw %+.4f: %+.3f m ahead, expected +0.960%s\n", yaw, ahead, ok ? "" : "  WRONG");
  }
  return wrong != 0;
}
