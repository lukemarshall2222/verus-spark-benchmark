procedure Spark_Escape_Hatches with SPARK_Mode is
   X : Integer := 0;
   pragma Assume (X = 1);
   pragma Annotate (GNATprove, False_Positive, "fixture");
   pragma Annotate (GNATprove, Intentional, "fixture");
   procedure Off with SPARK_Mode => Off is
   begin
      null;
   end Off;
   procedure Skipped with Annotate => (GNATprove, Skip_Proof) is
   begin
      X := X + 1;
   end Skipped;
   procedure Fully_Skipped with Annotate => (GNATprove, Skip_Flow_And_Proof) is
   begin
      X := X + 1;
   end Fully_Skipped;
begin
   Off;
   Skipped;
   Fully_Skipped;
end Spark_Escape_Hatches;

