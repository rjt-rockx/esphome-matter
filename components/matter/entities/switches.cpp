#include "esphome/core/defines.h"
#if defined(USE_MATTER) && defined(USE_SWITCH)

#include "../matter_component.h"
#include "esphome/core/log.h"
#include "switches.h"

#include <esp_matter.h>
#include <platform/CHIPDeviceLayer.h>

static const char *const TAG = "matter";

namespace esphome::matter {

// How long a switch may take to reach the state that Matter asked for, before
// Matter is told that it didn't change.
static constexpr uint32_t SWITCH_SETTLE_TIME_MS = 1000;
static constexpr uint32_t SCHEDULE_RETRY_MS = 50;

void MatterComponent::register_switch(switch_::Switch *sw, uint16_t endpoint_id) {
  this->mappings_.push_back(new MatterSwitchMapping(sw, endpoint_id));
}

MatterSwitchMapping::MatterSwitchMapping(switch_::Switch *sw, uint16_t endpoint_id)
    : MatterEndpointMappingBase(endpoint_id), switch_(sw) {}

void MatterSwitchMapping::initialize() {
  using namespace chip::app::Clusters;

  global_matter_component->register_attribute_callback(
      this->endpoint_id(), OnOff::Id, OnOff::Attributes::OnOff::Id, [this](const esp_matter_attr_val_t &value) {
        bool on = value.val.b;
        global_matter_component->defer_to_main_loop([this, on]() { this->apply_(on); });
      });
  this->switch_->add_on_state_callback([this](bool) { this->push_(); });

  // The restore_mode of the switch decides its state after a restart, unless a
  // controller has set StartUpOnOff.
  chip::DeviceLayer::SystemLayer().ScheduleLambda([this]() {
    esp_matter_attr_val_t start_up;
    if (esp_matter::attribute::get_val(this->endpoint_id(), OnOff::Id, OnOff::Attributes::StartUpOnOff::Id,
                                       &start_up) == ESP_OK &&
        !start_up.is_null()) {
      global_matter_component->replay_attribute_callback(this->endpoint_id(), OnOff::Id, OnOff::Attributes::OnOff::Id);
    } else {
      global_matter_component->defer_to_main_loop([this]() { this->push_(); });
    }
  });
}

void MatterSwitchMapping::apply_(bool on) {
  if (this->switch_->state == on)
    return;
  this->switch_->control(on);
  // The switch may refuse the command, for example because of an interlock.
  // Nothing is published then, so Matter has to be corrected explicitly.
  if (this->switch_->state != on)
    global_matter_component->run_later(SWITCH_SETTLE_TIME_MS, [this]() { this->push_(); });
}

void MatterSwitchMapping::push_() {
  this->state_ = this->switch_->state;
  // Work that is already scheduled picks up the new state.
  if (this->write_scheduled_.exchange(true))
    return;
  CHIP_ERROR err = chip::DeviceLayer::PlatformMgr().ScheduleWork(MatterSwitchMapping::write_attribute,
                                                                 reinterpret_cast<intptr_t>(this));
  if (err != CHIP_NO_ERROR) {
    // The event queue of Matter is full.
    ESP_LOGV(TAG, "Retrying switch update of endpoint %u: %s", this->endpoint_id(), err.AsString());
    this->write_scheduled_ = false;
    global_matter_component->run_later(SCHEDULE_RETRY_MS, [this]() { this->push_(); });
  }
}

void MatterSwitchMapping::write_attribute(intptr_t context) {
  using namespace chip::app::Clusters;
  auto *mapping = reinterpret_cast<MatterSwitchMapping *>(context);
  // Must be cleared before reading the state, so a change after this point
  // schedules another write.
  mapping->write_scheduled_ = false;
  esp_matter_attr_val_t value = esp_matter_bool(mapping->state_);
  // Unlike update(), report() doesn't call the attribute callback.
  esp_err_t err =
      esp_matter::attribute::report(mapping->endpoint_id(), OnOff::Id, OnOff::Attributes::OnOff::Id, &value);
  if (err != ESP_OK)
    ESP_LOGE(TAG, "Failed to report switch state of endpoint %u: %s", mapping->endpoint_id(), esp_err_to_name(err));
}

}  // namespace esphome::matter

#endif  // USE_MATTER && USE_SWITCH
