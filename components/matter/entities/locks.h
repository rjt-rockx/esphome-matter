#pragma once

#include "esphome/core/defines.h"
#if defined(USE_MATTER) && defined(USE_LOCK) && defined(USE_MATTER_DOOR_LOCK)

#include "../matter_endpoints.h"
#include "esphome/components/lock/lock.h"

#include <atomic>
#include <cstdint>

namespace esphome::matter {

// Makes the Door Lock cluster of an endpoint follow an ESPHome lock, and passes
// LockDoor and UnlockDoor on to the lock.
//
// The lock is the source of truth. A command never changes LockState by itself:
// only a state that the lock publishes does, so a command that the lock refuses
// or fails to carry out leaves Matter showing the real state.
class MatterLockMapping : public MatterEndpointMappingBase {
 public:
  MatterLockMapping(lock::Lock *lock, uint16_t endpoint_id);

  void initialize() override;

  // Matter thread. Returns false if no lock is bound to the endpoint.
  static bool command(uint16_t endpoint_id, bool lock);

 protected:
  // Main loop
  void push_();
  // Matter thread
  static void write_attribute(intptr_t context);

  // Filled during setup, before Matter is started.
  static inline MatterLockMapping *first{nullptr};
  MatterLockMapping *next_{nullptr};

  lock::Lock *lock_;
  std::atomic<lock::LockState> state_{lock::LOCK_STATE_NONE};
  std::atomic<bool> write_scheduled_{false};
};

}  // namespace esphome::matter

#endif  // USE_MATTER && USE_LOCK && USE_MATTER_DOOR_LOCK
