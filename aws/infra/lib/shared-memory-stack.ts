import * as cdk from "aws-cdk-lib";
import { Construct } from "constructs";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as rds from "aws-cdk-lib/aws-rds";
import * as lambda from "aws-cdk-lib/aws-lambda";
import { NodejsFunction } from "aws-cdk-lib/aws-lambda-nodejs";
import * as apigwv2 from "aws-cdk-lib/aws-apigatewayv2";
import { HttpLambdaIntegration } from "aws-cdk-lib/aws-apigatewayv2-integrations";
import * as secretsmanager from "aws-cdk-lib/aws-secretsmanager";
import * as events from "aws-cdk-lib/aws-events";
import * as targets from "aws-cdk-lib/aws-events-targets";
import * as iam from "aws-cdk-lib/aws-iam";
import * as path from "node:path";
import * as crypto from "node:crypto";

export class SharedMemoryStack extends cdk.Stack {
  constructor(scope: Construct, id: string, props?: cdk.StackProps) {
    super(scope, id, props);

    // Aurora stays private; Lambda uses RDS Data API + Bedrock over the AWS network (no NAT, no EC2).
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

    // Client Bearer token (64 hex) + workspace — seeded into memory_clients by Lambda ensureSchema.
    const memoryToken = crypto.randomBytes(32).hex();
    const memoryTokenSecret = new secretsmanager.Secret(this, "MemoryTokenSecret", {
      description: "SHARED_MEMORY_TOKEN for clients (Bearer)",
      secretObjectValue: {
        token: cdk.SecretValue.unsafePlainText(memoryToken),
        workspace: cdk.SecretValue.unsafePlainText("handoffs"),
      },
    });

    const cluster = new rds.DatabaseCluster(this, "MemoryAurora", {
      engine: rds.DatabaseClusterEngine.auroraPostgres({
        version: rds.AuroraPostgresEngineVersion.VER_16_6,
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

    const fn = new NodejsFunction(this, "MemoryFn", {
      entry: path.join(__dirname, "../../lambda/memory/index.mjs"),
      handler: "handler",
      runtime: lambda.Runtime.NODEJS_20_X,
      timeout: cdk.Duration.seconds(60),
      memorySize: 1024,
      environment: {
        CLUSTER_ARN: cluster.clusterArn,
        DB_SECRET_ARN: cluster.secret!.secretArn,
        DB_NAME: "sharedmemory",
        MEMORY_TOKEN_SECRET_ARN: memoryTokenSecret.secretArn,
        EMBED_MODEL: "amazon.titan-embed-text-v2:0",
        MEMORY_RETENTION_DAYS: "90",
        MEMORY_MAX_ROWS: "5000",
        DEDUPE_THRESHOLD: "0.88",
      },
      bundling: {
        format: lambda.OutputFormat.ESM,
        target: "node20",
        mainFields: ["module", "main"],
        banner: "import { createRequire } from 'module'; const require = createRequire(import.meta.url);",
        nodeModules: [
          "@aws-sdk/client-bedrock-runtime",
          "@aws-sdk/client-rds-data",
          "@aws-sdk/client-secrets-manager",
        ],
      },
    });

    cluster.secret!.grantRead(fn);
    memoryTokenSecret.grantRead(fn);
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
        allowOrigins: ["https://chatgpt.com", "https://chat.openai.com", "https://www.chatgpt.com"],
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

    new events.Rule(this, "HourlyEvict", {
      schedule: events.Schedule.rate(cdk.Duration.hours(1)),
      description: "Evict stale non-pin shared memories",
      targets: [
        new targets.LambdaFunction(fn, {
          event: events.RuleTargetInput.fromObject({ source: "aws.events", evict_all: true }),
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
    new cdk.CfnOutput(this, "DbSecretArn", { value: cluster.secret!.secretArn });
    new cdk.CfnOutput(this, "ChatGptMcpHint", {
      value: `${httpApi.apiEndpoint}/mcp/<SHARED_MEMORY_TOKEN>`,
      description: "ChatGPT plugin URL pattern (No authentication)",
    });
  }
}
