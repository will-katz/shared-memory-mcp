const cdk = require("aws-cdk-lib");
const ec2 = require("aws-cdk-lib/aws-ec2");
const rds = require("aws-cdk-lib/aws-rds");
const lambda = require("aws-cdk-lib/aws-lambda");
const apigwv2 = require("aws-cdk-lib/aws-apigatewayv2");
const { HttpLambdaIntegration } = require("aws-cdk-lib/aws-apigatewayv2-integrations");
const secretsmanager = require("aws-cdk-lib/aws-secretsmanager");
const events = require("aws-cdk-lib/aws-events");
const targets = require("aws-cdk-lib/aws-events-targets");
const iam = require("aws-cdk-lib/aws-iam");
const path = require("node:path");
const crypto = require("node:crypto");

class SharedMemoryStack extends cdk.Stack {
  constructor(scope, id, props) {
    super(scope, id, props);

    const vpc = new ec2.Vpc(this, "MemoryVpc", {
      maxAzs: 2,
      natGateways: 0,
      subnetConfiguration: [
        { name: "isolated", subnetType: ec2.SubnetType.PRIVATE_ISOLATED, cidrMask: 24 },
      ],
    });

    const dbSecurityGroup = new ec2.SecurityGroup(this, "DbSg", {
      vpc,
      description: "Aurora shared-memory (Data API only; no public SQL)",
      allowAllOutbound: false,
    });

    // Prefer existing client token (CDK context memoryToken or SHARED_MEMORY_TOKEN) so cutover only flips URL.
    const providedToken =
      this.node.tryGetContext("memoryToken") || process.env.SHARED_MEMORY_TOKEN || "";
    const memoryToken =
      typeof providedToken === "string" && /^[a-f0-9]{64}$/.test(providedToken)
        ? providedToken
        : crypto.randomBytes(32).toString("hex");
    const workspaceName =
      this.node.tryGetContext("workspace") || process.env.SHARED_MEMORY_WORKSPACE || "handoffs";
    const memoryTokenSecret = new secretsmanager.Secret(this, "MemoryTokenSecret", {
      description: "SHARED_MEMORY_TOKEN for clients (Bearer)",
      secretObjectValue: {
        token: cdk.SecretValue.unsafePlainText(memoryToken),
        workspace: cdk.SecretValue.unsafePlainText(workspaceName),
      },
    });

    // Invite code for /install signup — mints a NEW private workspace per person (not the owner token).
    const signupInviteSecret = new secretsmanager.Secret(this, "SignupInviteSecret", {
      description: "Invite code for shared-memory self-serve signup",
      generateSecretString: {
        secretStringTemplate: JSON.stringify({}),
        generateStringKey: "invite",
        excludePunctuation: true,
        passwordLength: 32,
        requireEachIncludedType: false,
      },
    });

    const cluster = new rds.DatabaseCluster(this, "MemoryAurora", {
      engine: rds.DatabaseClusterEngine.auroraPostgres({
        version: rds.AuroraPostgresEngineVersion.VER_15_10,
      }),
      credentials: rds.Credentials.fromGeneratedSecret("memoryadmin", {
        secretName: "shared-memory/aurora",
      }),
      defaultDatabaseName: "sharedmemory",
      vpc,
      vpcSubnets: { subnetType: ec2.SubnetType.PRIVATE_ISOLATED },
      securityGroups: [dbSecurityGroup],
      writer: rds.ClusterInstance.serverlessV2("writer", {
        publiclyAccessible: false,
      }),
      serverlessV2MinCapacity: 0.5,
      serverlessV2MaxCapacity: 4,
      storageEncrypted: true,
      enableDataApi: true,
      backup: { retention: cdk.Duration.days(7) },
      removalPolicy: cdk.RemovalPolicy.SNAPSHOT,
    });

    // Pre-bundled with esbuild (see aws/scripts/bundle-lambda.sh).
    const fn = new lambda.Function(this, "MemoryFn", {
      code: lambda.Code.fromAsset(path.join(__dirname, "../../lambda/memory/dist")),
      handler: "index.handler",
      runtime: lambda.Runtime.NODEJS_22_X,
      timeout: cdk.Duration.seconds(60),
      memorySize: 1024,
      environment: {
        CLUSTER_ARN: cluster.clusterArn,
        DB_SECRET_ARN: cluster.secret.secretArn,
        DB_NAME: "sharedmemory",
        MEMORY_TOKEN_SECRET_ARN: memoryTokenSecret.secretArn,
        SIGNUP_INVITE_SECRET_ARN: signupInviteSecret.secretArn,
        EMBED_MODEL: "amazon.titan-embed-text-v2:0",
        MEMORY_RETENTION_DAYS: "90",
        MEMORY_MAX_ROWS: "5000",
        DEDUPE_THRESHOLD: "0.88",
      },
    });

    cluster.secret.grantRead(fn);
    memoryTokenSecret.grantRead(fn);
    signupInviteSecret.grantRead(fn);
    fn.addToRolePolicy(
      new iam.PolicyStatement({
        actions: [
          "rds-data:ExecuteStatement",
          "rds-data:BatchExecuteStatement",
          "rds-data:BeginTransaction",
          "rds-data:CommitTransaction",
          "rds-data:RollbackTransaction",
        ],
        resources: [cluster.clusterArn],
      }),
    );
    fn.addToRolePolicy(
      new iam.PolicyStatement({
        actions: ["bedrock:InvokeModel"],
        resources: [
          `arn:aws:bedrock:${this.region}::foundation-model/amazon.titan-embed-text-v2:0`,
        ],
      }),
    );

    const httpApi = new apigwv2.HttpApi(this, "MemoryHttpApi", {
      apiName: "shared-memory",
      description: "Shared-memory save/search/evict + MCP",
      corsPreflight: {
        allowHeaders: [
          "Authorization",
          "Content-Type",
          "Accept",
          "MCP-Protocol-Version",
          "Mcp-Session-Id",
          "Last-Event-ID",
          "X-CSRF-Token",
          "X-Sync-Session",
        ],
        allowMethods: [
          apigwv2.CorsHttpMethod.GET,
          apigwv2.CorsHttpMethod.POST,
          apigwv2.CorsHttpMethod.OPTIONS,
          apigwv2.CorsHttpMethod.DELETE,
        ],
        allowOrigins: [
          "https://chatgpt.com",
          "https://chat.openai.com",
          "https://www.chatgpt.com",
        ],
        maxAge: cdk.Duration.days(1),
      },
    });

    const integration = new HttpLambdaIntegration("MemoryIntegration", fn);
    httpApi.addRoutes({
      path: "/{proxy+}",
      methods: [apigwv2.HttpMethod.ANY],
      integration,
    });
    httpApi.addRoutes({
      path: "/",
      methods: [apigwv2.HttpMethod.ANY],
      integration,
    });

    fn.addEnvironment("PUBLIC_ORIGIN", httpApi.apiEndpoint);

    new events.Rule(this, "HourlyEvict", {
      schedule: events.Schedule.rate(cdk.Duration.hours(1)),
      description: "Evict stale non-pin shared memories",
      targets: [
        new targets.LambdaFunction(fn, {
          event: events.RuleTargetInput.fromObject({
            source: "aws.events",
            evict_all: true,
          }),
        }),
      ],
    });

    new cdk.CfnOutput(this, "ApiOrigin", {
      value: httpApi.apiEndpoint,
      description: "Set SHARED_MEMORY_URL to this HTTPS origin (no path)",
    });
    new cdk.CfnOutput(this, "MemoryTokenSecretArn", {
      value: memoryTokenSecret.secretArn,
      description: "Secrets Manager ARN holding SHARED_MEMORY_TOKEN",
    });
    new cdk.CfnOutput(this, "ClusterArn", { value: cluster.clusterArn });
    new cdk.CfnOutput(this, "DbSecretArn", { value: cluster.secret.secretArn });
    new cdk.CfnOutput(this, "ChatGptMcpHint", {
      value: `${httpApi.apiEndpoint}/mcp/<SHARED_MEMORY_TOKEN>`,
      description: "ChatGPT plugin URL pattern (No authentication)",
    });
    new cdk.CfnOutput(this, "SignupInviteSecretArn", {
      value: signupInviteSecret.secretArn,
      description: "Secrets Manager ARN with invite key; share /install?invite=… only",
    });
    new cdk.CfnOutput(this, "InstallPage", {
      value: `${httpApi.apiEndpoint}/install`,
      description: "Non-technical signup page (append ?invite= from SignupInviteSecret)",
    });

  }
}

module.exports = { SharedMemoryStack };
