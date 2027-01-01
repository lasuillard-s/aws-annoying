## Requirements

Starting May 28, 2027, AWS only accepts sessions whose `ssmmessages:OpenDataChannel` request is signed and allowed by IAM. To keep using the commands below:

- Install [Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html) **1.2.814.0** or later. AWS requires 1.2.764.0, but versions before 1.2.814.0 can't sign requests with `aws login`, SSO or assumed role credentials. Check yours with `session-manager-plugin --version`.
- Allow `ssmmessages:OpenDataChannel` for the IAM user or role that starts the session:

    ```json
    {
      "Sid": "AllowOpenDataChannel",
      "Effect": "Allow",
      "Action": "ssmmessages:OpenDataChannel",
      "Resource": "arn:aws:ssm:*:*:session/*"
    }
    ```

    If a service control policy, permissions boundary or VPC endpoint policy for `ssmmessages` restricts Session Manager, allow the action there too.

## `aws-annoying session-manager port-forward`

::: aws_annoying._cli.session_manager.port_forward.port_forward
    options:
        show_signature: false

## `aws-annoying session-manager start`

::: aws_annoying._cli.session_manager.start.start
    options:
        show_signature: false
