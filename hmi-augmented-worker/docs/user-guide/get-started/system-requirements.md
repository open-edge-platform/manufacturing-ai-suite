# System Requirements

This page provides detailed hardware, software, and platform requirements to help you set up and run the application efficiently.

For quick deployment of hardware components, you can use
[Edge Developer Kit Reference Scripts](https://github.com/open-edge-platform/edge-developer-kit-reference-scripts)
provided as part of Open Edge Platform.

The `Chat Question & Answer Core` sample application system requirements are documented on [this](https://docs.openedgeplatform.intel.com/dev/edge-ai-libraries/chat-question-and-answer-core/get-started/system-requirements.html) page. The Intel® Core&trade; portfolio mentioned in that page is applicable for the `HMI Augmented Worker` sample application too. The delta configurations are described below.

## Minimum Requirements

| Component           | Specification                                                                                   |
|---------------------|-------------------------------------------------------------------------------------------------|
| **Processor**       | 14th Gen Intel® Core™ processor or later                                                        |
| **RAM**             | Minimum 32 GB                                                                                   |
| **Storage**         | Minimum 64 GB                                                                                   |

## Software Requirements

**Required Software**:

- Operating System Ubuntu 24.04/Ubuntu 26.04
- [Docker](https://docs.docker.com/engine/install/ubuntu/) and [Docker Compose](https://docs.docker.com/compose/install/)
- Python 3.10+
- (Optional) A Type-2 hypervisor, such as KVM/QEMU, to host the Windows® VM

## Validated Platforms

| Product / Family                            | Host OS                         |
|---------------------------------------------|---------------------------------|
| Intel® Core™ i7-14700 (14th Gen), 32 GB RAM | Ubuntu 24.04 / Ubuntu 26.04 LTS, optionally with a Windows® VM |

## Validation

Ensure all required software is installed and configured before proceeding to [Get Started](../get-started.md).

## Supporting Resources

- [Overview](../index.md)
- [Get Started Guide](../get-started.md)
