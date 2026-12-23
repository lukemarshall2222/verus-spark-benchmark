with Trusted;
procedure Main with SPARK_Mode is
begin
   Trusted.False_Claim;
   pragma Assert (False);
end Main;
