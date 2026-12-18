feat(t3code): run T3 Code under its own background service

A server started by our t3-serve unit cannot update itself from a remote
client; only one started by t3's launcher can. Replace the stowed unit and
start script with a t3-service target that installs `t3 service install`
and retires a legacy t3-serve unit on existing machines.
