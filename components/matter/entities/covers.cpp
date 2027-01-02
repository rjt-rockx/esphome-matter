#include "esphome/core/defines.h"
#if defined(USE_MATTER) && defined(USE_COVER)

#include "../matter_component.h"
#include "esphome/core/log.h"
#include "covers.h"

#include <app/clusters/window-covering-server/window-covering-server.h>
#include <esp_matter.h>
#include <platform/CHIPDeviceLayer.h>

#include <cmath>

static const char *const TAG = "matter";

namespace esphome::matter {

namespace wc = chip::app::Clusters::WindowCovering;

// How long a cover may take to start moving, before Matter is told that it
// didn't accept the command.
static constexpr uint32_t COVER_SETTLE_TIME_MS = 1000;
static constexpr uint32_t SCHEDULE_RETRY_MS = 50;
// A moving cover that is further past a Matter target than this is going
// somewhere else, for example because of a button on the device.
static constexpr int32_t OVERSHOOT = 200;

static constexpr int32_t MATTER_OPEN = 0;
static constexpr int32_t MATTER_CLOSED = 10000;

static uint16_t to_matter(float position) { return std::lround((1.0f - position) * MATTER_CLOSED); }
static float from_matter(int32_t position) { return 1.0f - static_cast<float>(position) / MATTER_CLOSED; }

void MatterComponent::configure_cover(cover::Cover *cover, uint16_t endpoint_id,
                                      esp_matter::cluster::window_covering::config_t &config) {
  namespace feature = esp_matter::cluster::window_covering::feature;
  auto *mapping = new MatterCoverMapping(cover, endpoint_id);
  this->mappings_.push_back(mapping);

  config.delegate = static_cast<wc::Delegate *>(mapping);
  uint8_t status =
      chip::to_underlying(wc::ConfigStatus::kOperational) | chip::to_underlying(wc::ConfigStatus::kLiftPositionAware);
  // Only the cover knows whether it can tilt, and only at runtime.
  if (cover->get_traits().get_supports_tilt()) {
    config.feature_flags |= feature::tilt::get_id() | feature::position_aware_tilt::get_id();
    config.type = chip::to_underlying(wc::Type::kTiltBlindLiftAndTilt);
    status |= chip::to_underlying(wc::ConfigStatus::kTiltPositionAware);
  }
  config.config_status = status;
}

void MatterCoverMapping::initialize() {
  // esp-matter stores these in flash on every change, which is often while the
  // cover moves. This limits it to once every few seconds.
  for (uint32_t attribute_id :
       {wc::Attributes::CurrentPositionLiftPercent100ths::Id, wc::Attributes::CurrentPositionLiftPercentage::Id,
        wc::Attributes::CurrentPositionTiltPercent100ths::Id, wc::Attributes::CurrentPositionTiltPercentage::Id}) {
    if (auto *attribute = esp_matter::attribute::get(this->endpoint_id(), wc::Id, attribute_id))
      esp_matter::attribute::set_deferred_persistence(attribute);
  }

  this->cover_->add_on_state_callback([this]() { this->push_(); });
  this->push_();
}

// The cluster has already set the target attribute. It calls this once for lift
// and once for tilt, which are combined into a single call of the cover.
CHIP_ERROR MatterCoverMapping::HandleMovement(wc::WindowCoveringType type) {
  bool lift = type == wc::WindowCoveringType::Lift;
  esp_matter_attr_val_t value;
  uint32_t attribute_id =
      lift ? wc::Attributes::TargetPositionLiftPercent100ths::Id : wc::Attributes::TargetPositionTiltPercent100ths::Id;
  if (esp_matter::attribute::get_val(this->endpoint_id(), wc::Id, attribute_id, &value) != ESP_OK || value.is_null())
    return CHIP_ERROR_INCORRECT_STATE;

  bool scheduled = this->command_lift_ != NONE || this->command_tilt_ != NONE;
  (lift ? this->command_lift_ : this->command_tilt_) = value.val.u16;
  // Runs after the cluster is done with the command.
  if (!scheduled &&
      chip::DeviceLayer::SystemLayer().ScheduleLambda([this]() { this->send_command_(); }) != CHIP_NO_ERROR)
    this->send_command_();
  return CHIP_NO_ERROR;
}

void MatterCoverMapping::send_command_() {
  int32_t lift = this->command_lift_, tilt = this->command_tilt_;
  this->command_lift_ = this->command_tilt_ = NONE;
  if (lift != NONE || tilt != NONE)
    global_matter_component->defer_to_main_loop([this, lift, tilt]() { this->move_(lift, tilt); });
}

CHIP_ERROR MatterCoverMapping::HandleStopMotion() {
  // A command that hasn't been passed on yet is cancelled by this one.
  this->command_lift_ = this->command_tilt_ = NONE;
  global_matter_component->defer_to_main_loop([this]() { this->stop_(); });
  // Keeps the cluster from setting the target to the current position. That is
  // done by push_(), once the cover has stopped.
  return CHIP_ERROR_IN_PROGRESS;
}

void MatterCoverMapping::move_(int32_t lift, int32_t tilt) {
  auto traits = this->cover_->get_traits();
  auto call = this->cover_->make_call();
  if (lift != NONE) {
    // A cover without position support can only go to one of the ends.
    if (!traits.get_supports_position())
      lift = lift < MATTER_CLOSED / 2 ? MATTER_OPEN : MATTER_CLOSED;
    if (lift == MATTER_OPEN) {
      call.set_command_open();
    } else if (lift == MATTER_CLOSED) {
      call.set_command_close();
    } else {
      call.set_position(from_matter(lift));
    }
    this->target_lift_ = lift;
  }
  if (tilt != NONE) {
    call.set_tilt(from_matter(tilt));
    this->target_tilt_ = tilt;
  }
  this->starting_ = true;
  uint32_t command = ++this->command_count_;
  call.perform();

  // The cover may refuse the command, for example because of a safety switch.
  // It may not publish anything then, so Matter has to be corrected explicitly.
  global_matter_component->run_later(COVER_SETTLE_TIME_MS, [this, command]() {
    if (command != this->command_count_)
      return;
    this->starting_ = false;
    this->push_();
  });
}

void MatterCoverMapping::stop_() {
  // A cover that can't stop keeps going to its target.
  if (this->cover_->get_traits().get_supports_stop()) {
    this->target_lift_ = this->target_tilt_ = NONE;
    this->starting_ = false;
    this->command_count_++;
    this->cover_->make_call().set_command_stop().perform();
  }
  this->push_();
}

void MatterCoverMapping::push_() {
  auto operation = this->cover_->current_operation;
  uint16_t lift = to_matter(this->cover_->position);
  uint16_t tilt = to_matter(this->cover_->tilt);

  if (operation == cover::COVER_OPERATION_IDLE) {
    if (!this->starting_)
      this->target_lift_ = this->target_tilt_ = NONE;
    this->lift_target_ = this->target_lift_ != NONE ? this->target_lift_ : lift;
    this->operation_ = chip::to_underlying(wc::OperationalState::Stall);
  } else {
    bool opening = operation == cover::COVER_OPERATION_OPENING;
    // Forget the Matter target if the cover is moving away from it. ESPHome
    // doesn't tell where it is going then, so report the end it is moving to.
    if (this->target_lift_ != NONE && (opening ? lift - this->target_lift_ : this->target_lift_ - lift) < -OVERSHOOT)
      this->target_lift_ = NONE;
    this->lift_target_ = this->target_lift_ != NONE ? this->target_lift_ : (opening ? MATTER_OPEN : MATTER_CLOSED);
    this->operation_ =
        chip::to_underlying(opening ? wc::OperationalState::MovingUpOrOpen : wc::OperationalState::MovingDownOrClose);
    this->starting_ = false;
  }
  this->lift_ = lift;
  this->tilt_ = tilt;
  this->tilt_target_ = this->target_tilt_ != NONE ? this->target_tilt_ : tilt;

  // Work that is already scheduled picks up the new state.
  if (this->write_scheduled_.exchange(true))
    return;
  CHIP_ERROR err = chip::DeviceLayer::PlatformMgr().ScheduleWork(MatterCoverMapping::write_attributes,
                                                                 reinterpret_cast<intptr_t>(this));
  if (err != CHIP_NO_ERROR) {
    // The event queue of Matter is full.
    ESP_LOGV(TAG, "Retrying cover update of endpoint %u: %s", this->endpoint_id(), err.AsString());
    this->write_scheduled_ = false;
    global_matter_component->run_later(SCHEDULE_RETRY_MS, [this]() { this->push_(); });
  }
}

void MatterCoverMapping::write_attributes(intptr_t context) {
  auto *mapping = reinterpret_cast<MatterCoverMapping *>(context);
  // Must be cleared before reading the state, so a change after this point
  // schedules another write.
  mapping->write_scheduled_ = false;

  auto report = [mapping](uint32_t attribute_id, esp_matter_attr_val_t value) {
    // Unlike update(), report() doesn't call the attribute callback.
    esp_err_t err = esp_matter::attribute::report(mapping->endpoint_id(), wc::Id, attribute_id, &value);
    if (err != ESP_OK)
      ESP_LOGE(TAG, "Failed to report cover state of endpoint %u: %s", mapping->endpoint_id(), esp_err_to_name(err));
  };
  auto position = [](uint16_t value) { return esp_matter_nullable_uint16(nullable<uint16_t>(value)); };

  report(wc::Attributes::CurrentPositionLiftPercent100ths::Id, position(mapping->lift_));
  report(wc::Attributes::TargetPositionLiftPercent100ths::Id, position(mapping->lift_target_));
  if (mapping->cover_->get_traits().get_supports_tilt()) {
    report(wc::Attributes::CurrentPositionTiltPercent100ths::Id, position(mapping->tilt_));
    report(wc::Attributes::TargetPositionTiltPercent100ths::Id, position(mapping->tilt_target_));
  }
  // Global and lift status. ESPHome doesn't tell whether lift or tilt moves.
  // Written last, because setting a target makes the cluster guess this.
  uint8_t operation = mapping->operation_;
  report(wc::Attributes::OperationalStatus::Id, esp_matter_bitmap8(operation | (operation << 2)));
}

}  // namespace esphome::matter

#endif  // USE_MATTER && USE_COVER
