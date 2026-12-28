# 0008. Verify sandbox isolation with escape tests

Status: accepted.

## Decision

Run automated escape tests on the host with real role settings, as both the sandbox user and root. Run them after sandbox updates and cover every kit and each new kind of permission. Record accepted exceptions and test that their behavior stays within the accepted limits.

## Options

- Trust the vendor's description of its defaults (retrospective).
- Check isolation manually once (retrospective).
- Use repeatable tests of the sandbox boundary (chosen).

## Reasons

- The tests define what a replacement sandbox adapter must enforce. [Vision, section 4.8](../VISION.md#48-boundaries-and-adapters)
- Real runs exposed defaults that needed tighter settings, including SSH agent forwarding and kit network access.

## Limits

The sandbox kit's built-in MCP gateway could not be fully closed. The accepted exception is tested with no servers connected.
