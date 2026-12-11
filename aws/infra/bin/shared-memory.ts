#!/usr/bin/env node
import "source-map-support/register";
import * as cdk from "aws-cdk-lib";
import { SharedMemoryStack } from "../lib/shared-memory-stack";

const app = new cdk.App();
new SharedMemoryStack(app, "SharedMemoryStack", {
  env: {
    account: process.env.CDK_DEFAULT_ACCOUNT,
    region: process.env.CDK_DEFAULT_REGION || process.env.AWS_REGION || "us-east-1",
  },
  description: "Shared-memory API: API Gateway + Lambda + Aurora PostgreSQL (pgvector) + Bedrock",
});
