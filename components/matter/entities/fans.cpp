#include "esphome/core/defines.h"
#if defined(USE_MATTER) && defined(USE_MATTER_FAN)

#include "../matter_component.h"
#include "esphome/core/log.h"
#include "fans.h"

#include <app/clusters/fan-control-server/CodegenIntegration.h>
#include <esp_matter.h>
#include <platform/CHIPDeviceLayer.h>

#include <algorithm>

static const char *const TAG = "matter";

namespace esphome::matter {

using namespace chip::app::Clusters;

// How long a fan may take to reach the state that Matter asked for, before
// Matter is told that it didn't change.
static constexpr uint32_t FAN_SETTLE_TIME_MS = 1000;
static constexpr uint32_t SCHEDULE_RETRY_MS = 50;
// The largest SpeedMax that Matter allows.
static constexpr int MAX_SPEED_MAX = 100;

// A fan without speeds counts as a fan with a single one.
static int speed_count(fan::Fan *fan) {
  auto traits = fan->get_traits();
  return traits.supports_speed() ? std::max(traits.supported_speed_count(), 1) : 1;
}

// The speed of the fan for a percentage, rounded up like the cluster does.
static int speed_from_percent(fan::Fan *fan, int percent) { return (speed_count(fan) * percent + 99) / 100; }

uint8_t fan_mode_sequence(fan::Fan *fan) {
  using Sequence = FanControl::FanModeSequenceEnum;
  int count = speed_count(fan);
  if (count == 1)
    return chip::to_underlying(Sequence::kOffHigh);
  return chip::to_underlying(count == 2 ? Sequence::kOffLowHigh : Sequence::kOffLowMedHigh);
}

bool add_fan_features(esp_matter::endpoint_t *endpoint, fan::Fan *fan) {
  namespace feature = esp_matter::cluster::fan_control::feature;
  auto *cluster = esp_matter::cluster::get(endpoint, FanControl::Id);
  if (cluster == nullptr)
    return false;
  auto traits = fan->get_traits();
  if (traits.supports_speed()) {
    feature::multi_speed::config_t config;
    config.speed_max = std::min(speed_count(fan), MAX_SPEED_MAX);
    if (feature::multi_speed::add(cluster, &config) != ESP_OK)
      return false;
  }
  if (traits.supports_oscillation()) {
    feature::rocking::config_t config;
    // ESPHome doesn't know around which axis a fan oscillates. Most fans turn left and right.
    config.rock_support = chip::to_underlying(FanControl::RockBitmap::kRockLeftRight);
    if (feature::rocking::add(cluster, &config) != ESP_OK)
      return false;
  }
  if (traits.supports_direction()) {
    feature::airflow_direction::config_t config;
    if (feature::airflow_direction::add(cluster, &config) != ESP_OK)
      return false;
  }
  return true;
}

void MatterComponent::register_fan(fan::Fan *fan, uint16_t endpoint_id) {
  this->mappings_.push_back(new MatterFanMapping(fan, endpoint_id));
}

MatterFanMapping::MatterFanMapping(fan::Fan *fan, uint16_t endpoint_id)
    : MatterEndpointMappingBase(endpoint_id), FanControl::Delegate(endpoint_id), fan_(fan) {}

void MatterFanMapping::initialize() {
  this->fan_->add_on_state_callback([this]() { this->push_(); });
  chip::DeviceLayer::SystemLayer().ScheduleLambda([this]() {
    FanControl::SetDefaultDelegate(this->endpoint_id(), this);
    // The restore_mode of the fan decides its state after a restart.
    global_matter_component->defer_to_main_loop([this]() { this->push_(); });
  });
}

chip::Protocols::InteractionModel::Status MatterFanMapping::HandleStep(FanControl::StepDirectionEnum direction,
                                                                       bool wrap, bool lowest_off) {
  // The Step feature isn't enabled.
  return chip::Protocols::InteractionModel::Status::UnsupportedCommand;
}

void MatterFanMapping::OnFanDriveStateChanged(const FanControl::FanDriveState &state) {
  // The cluster derives PercentSetting from FanMode and SpeedSetting, so it covers all three.
  if (!state.percentSetting.IsNull())
    this->request_(this->percent_, state.percentSetting.Value());
}

void MatterFanMapping::OnRockSettingChanged(chip::BitMask<FanControl::RockBitmap> value) {
  this->request_(this->oscillating_, value.Raw() != 0);
}

void MatterFanMapping::OnAirflowDirectionChanged(FanControl::AirflowDirectionEnum value) {
  this->request_(this->reverse_, value == FanControl::AirflowDirectionEnum::kReverse);
}

void MatterFanMapping::request_(std::atomic<int> &target, int value) {
  if (this->writing_)
    return;
  target = value;
  global_matter_component->defer_to_main_loop([this]() { this->apply_(); });
}

void MatterFanMapping::apply_() {
  int percent = this->percent_.exchange(-1);
  int oscillating = this->oscillating_.exchange(-1);
  int reverse = this->reverse_.exchange(-1);
  // An earlier call has already applied everything.
  if (percent < 0 && oscillating < 0 && reverse < 0)
    return;

  auto call = this->fan_->make_call();
  bool change = false;
  if (percent >= 0) {
    bool on = percent > 0;
    int speed = on && this->fan_->get_traits().supports_speed() ? speed_from_percent(this->fan_, percent) : 0;
    if (this->fan_->state != on || (speed != 0 && this->fan_->speed != speed)) {
      call.set_state(on);
      if (speed != 0)
        call.set_speed(speed);
      change = true;
    }
  }
  if (oscillating >= 0 && this->fan_->oscillating != (oscillating != 0)) {
    call.set_oscillating(oscillating != 0);
    change = true;
  }
  auto direction = reverse > 0 ? fan::FanDirection::REVERSE : fan::FanDirection::FORWARD;
  if (reverse >= 0 && this->fan_->direction != direction) {
    call.set_direction(direction);
    change = true;
  }
  if (change)
    call.perform();

  // The fan may refuse the command and publish nothing, so Matter has to be
  // corrected explicitly. A fan that is just slow gets some time first.
  bool refused = (call.get_state().has_value() && this->fan_->state != *call.get_state()) ||
                 (call.get_speed().has_value() && this->fan_->speed != *call.get_speed()) ||
                 (call.get_oscillating().has_value() && this->fan_->oscillating != *call.get_oscillating()) ||
                 (call.get_direction().has_value() && this->fan_->direction != *call.get_direction());
  if (refused) {
    global_matter_component->run_later(FAN_SETTLE_TIME_MS, [this]() { this->push_(); });
  } else {
    // Also needed without a change: PercentCurrent may not match the setting yet.
    this->push_();
  }
}

void MatterFanMapping::push_() {
  this->state_ = static_cast<uint32_t>(this->fan_->state) | static_cast<uint32_t>(this->fan_->oscillating) << 1 |
                 static_cast<uint32_t>(this->fan_->direction == fan::FanDirection::REVERSE) << 2 |
                 static_cast<uint32_t>(this->fan_->speed) << 8;
  // Work that is already scheduled picks up the new state.
  if (this->write_scheduled_.exchange(true))
    return;
  CHIP_ERROR err = chip::DeviceLayer::PlatformMgr().ScheduleWork(MatterFanMapping::write_attributes,
                                                                 reinterpret_cast<intptr_t>(this));
  if (err != CHIP_NO_ERROR) {
    // The event queue of Matter is full.
    ESP_LOGV(TAG, "Retrying fan update of endpoint %u: %s", this->endpoint_id(), err.AsString());
    this->write_scheduled_ = false;
    global_matter_component->run_later(SCHEDULE_RETRY_MS, [this]() { this->push_(); });
  }
}

void MatterFanMapping::write_attributes(intptr_t context) {
  auto *mapping = reinterpret_cast<MatterFanMapping *>(context);
  // Must be cleared before reading the state, so a change after this point
  // schedules another write.
  mapping->write_scheduled_ = false;
  uint32_t state = mapping->state_;
  auto *cluster = FanControl::FindClusterOnEndpoint(mapping->endpoint_id());
  if (cluster == nullptr) {
    ESP_LOGE(TAG, "No Fan Control cluster on endpoint %u", mapping->endpoint_id());
    return;
  }

  bool on = state & 1;
  int count = speed_count(mapping->fan_);
  int speed = std::clamp(static_cast<int>(state >> 8), 1, count);
  int speed_max = std::min(count, MAX_SPEED_MAX);
  uint8_t matter_speed = on ? (speed * speed_max + count - 1) / count : 0;
  // At least 1, because 0 means off.
  chip::Percent percent = on ? std::max(speed * 100 / count, 1) : 0;

  mapping->writing_ = true;
  if (!on) {
    // Also sets both settings to 0.
    cluster->SetFanMode(FanControl::FanModeEnum::kOff);
  } else {
    // Also sets PercentSetting and FanMode. Does nothing without speeds.
    if (cluster->GetFeatureMap().Has(FanControl::Feature::kMultiSpeed))
      cluster->SetSpeedSetting(chip::app::DataModel::MakeNullable(matter_speed));
    // A percentage that means the current speed is kept, so a controller reads back what it wrote.
    auto setting = cluster->GetPercentSetting();
    if (setting.IsNull() || speed_from_percent(mapping->fan_, setting.Value()) != speed)
      cluster->SetPercentSetting(chip::app::DataModel::MakeNullable(percent));
  }
  cluster->SetPercentCurrent(percent);
  cluster->SetSpeedCurrent(matter_speed);
  if (cluster->GetFeatureMap().Has(FanControl::Feature::kRocking)) {
    uint8_t rock = state & 2 ? chip::to_underlying(FanControl::RockBitmap::kRockLeftRight) : 0;
    cluster->SetRockSetting(chip::BitMask<FanControl::RockBitmap>(rock));
  }
  if (cluster->GetFeatureMap().Has(FanControl::Feature::kAirflowDirection)) {
    cluster->SetAirflowDirection(state & 4 ? FanControl::AirflowDirectionEnum::kReverse
                                           : FanControl::AirflowDirectionEnum::kForward);
  }
  mapping->writing_ = false;
}

}  // namespace esphome::matter

#endif  // USE_MATTER && USE_MATTER_FAN
